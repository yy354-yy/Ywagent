<script setup lang="ts">
/* M3-05 配置对象发布页：智能体编制（六类对象引用）/ 草稿保存（CAS）/ 发布快照 /
 * 历史版本与回滚 / 资产范围与工具集维护。
 * 后端：core/api/v1/assistant.py + core/modules/assistant/service.py
 * 响应与请求体均按 raw snake_case 契约消费：capability_routes 的字典键（QA/RCA）
 * 不能被 camelCase 映射改写。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useToastStore } from '@/stores/toast'
import BaseCheckList from '@/components/ui/BaseCheckList.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import ConversationPolicyPanel from '@/components/assistant/ConversationPolicyPanel.vue'
import UserPreferencePanel from '@/components/assistant/UserPreferencePanel.vue'
import {
  COMMON_STATUS_LABELS,
  KNOWLEDGE_GRADE_LABELS,
  RELEASE_STATUS_LABELS,
  TOOL_OPTIONS,
  labelOf,
  toolLabel,
} from '@/utils/labels'
import {
  createAssetScope,
  createToolSet,
  fetchAssetScopes,
  fetchAssets,
  fetchAssistantActive,
  fetchAssistantConfigs,
  fetchAssistantReleases,
  fetchKnowledgeSets,
  fetchModelRoutes,
  fetchRuleSets,
  fetchToolSets,
  publishAssistantConfig,
  rollbackAssistantConfig,
  saveAssistantConfig,
  updateAssetScope,
  updateToolSet,
} from '@/api/endpoints'
import type {
  AssetDto,
  AssetScopeDto,
  AssistantConfigDto,
  KnowledgeSetDto,
  ReleaseRowDto,
  RuleSetDto,
  ToolSetDto,
} from '@/api/types'

const configs = ref<AssistantConfigDto[]>([])
const scopes = ref<AssetScopeDto[]>([])
const toolSets = ref<ToolSetDto[]>([])
const modelRoutes = ref<Array<Record<string, any>>>([])
const knowledgeSets = ref<KnowledgeSetDto[]>([])
const assets = ref<AssetDto[]>([])
const ruleSets = ref<RuleSetDto[]>([])
const active = ref<Record<string, unknown> | null>(null)
const loading = ref(false)
const error = ref('')
const toast = useToastStore()
const actingId = ref<number | null>(null)
/* 草稿/发布变更后通知下方「对话策略」面板重载配置列表。 */
const panelVersion = ref(0)

function message(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

function fmt(value: string | null): string {
  return value ? value.replace('T', ' ').slice(0, 19) : '—'
}

function tone(status: string): 'ok' | 'warning' | 'neutral' | 'critical' {
  if (status === 'PUBLISHED' || status === 'ACTIVE') return 'ok'
  if (status === 'DISABLED' || status === 'SUPERSEDED') return 'neutral'
  if (status === 'DRAFT' || status === 'READY') return 'warning'
  return 'critical'
}

function parseList(raw: string): string[] {
  return raw
    .split(/[,，\s]+/)
    .map((v) => v.trim())
    .filter(Boolean)
}

function parseJson(raw: string, field: string): Record<string, unknown> {
  const text = raw.trim()
  if (!text) return {}
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    throw new Error(`${field} 不是合法 JSON`)
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error(`${field} 必须是 JSON 对象`)
  }
  return parsed as Record<string, unknown>
}

async function loadAll(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [cfg, scopeRows, toolRows, routeRows, act] = await Promise.all([
      fetchAssistantConfigs(),
      fetchAssetScopes(),
      fetchToolSets(),
      fetchModelRoutes(),
      fetchAssistantActive(),
    ])
    configs.value = cfg
    scopes.value = scopeRows
    toolSets.value = toolRows
    modelRoutes.value = routeRows as Array<Record<string, any>>
    active.value = act
    // 选择器数据：单项失败不阻断页面（权限/空库时给出空列表）
    const [ksRows, assetPage, rsRows] = await Promise.all([
      fetchKnowledgeSets().catch(() => [] as KnowledgeSetDto[]),
      fetchAssets({ pageSize: 200 }).catch(() => ({ items: [] as AssetDto[], total: 0, page: 1, pageSize: 200 })),
      fetchRuleSets().catch(() => [] as RuleSetDto[]),
    ])
    knowledgeSets.value = ksRows
    assets.value = assetPage.items
    ruleSets.value = rsRows
  } catch (e) {
    error.value = message(e, '配置对象加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(loadAll)

const ksOptions = computed(() =>
  knowledgeSets.value.map((ks) => ({
    id: ks.ksId,
    label: ks.name,
    hint: [
      labelOf(KNOWLEDGE_GRADE_LABELS, ks.grade),
      ks.category || '未分类',
      `${ks.memberCount ?? 0} 篇`,
    ].join(' · '),
    disabled: ks.status !== 'ACTIVE',
  })),
)

const assetOptions = computed(() =>
  assets.value.map((a) => ({
    id: a.assetId,
    label: a.name,
    hint: `${a.assetType} · ${a.environment}${a.business ? ` · ${a.business}` : ''}`,
    disabled: a.status !== 'ACTIVE',
  })),
)

function scopeName(id: number | null): string {
  if (id == null) return '—'
  const row = scopes.value.find((s) => s.scope_id === id)
  return row ? row.name : `#${id}`
}

function toolSetName(id: number | null): string {
  if (id == null) return '—'
  const row = toolSets.value.find((t) => t.tool_set_id === id)
  return row ? row.name : `#${id}`
}

const activeSummary = computed(() => {
  if (!active.value) return '尚无线上发布版本（运行时走内置默认）'
  const name = String(active.value.name ?? '—')
  const version = String(active.value.release_version ?? '—')
  const scope = active.value.asset_scope as Record<string, unknown> | null | undefined
  const tools = active.value.tool_set as Record<string, unknown> | null | undefined
  const scopeText = scope ? String(scope.name ?? '—') : '—'
  const toolsText = tools ? `${(tools.tools as string[] | undefined)?.length ?? 0} 个工具` : '—'
  return `v${version} · ${name} · 资产范围 ${scopeText} · 工具集 ${toolsText}`
})

const configColumns: TableColumn[] = [
  { key: 'name', title: '名称' },
  { key: 'status', title: '状态', width: '100px' },
  { key: 'revision', title: '修订', width: '70px', mono: true },
  { key: 'asset_scope_id', title: '资产范围', width: '140px' },
  { key: 'rule_set_id', title: '规则集', width: '90px', mono: true },
  { key: 'tool_set_id', title: '工具集', width: '140px' },
  { key: 'knowledge_set_ids', title: '知识集', width: '120px', mono: true },
  { key: 'actions', title: '操作', width: '250px' },
]

const scopeColumns: TableColumn[] = [
  { key: 'name', title: '名称' },
  { key: 'business', title: '业务', width: '120px' },
  { key: 'environments', title: '环境', width: '140px' },
  { key: 'asset_ids', title: '资产 ID', width: '160px', mono: true },
  { key: 'status', title: '状态', width: '100px' },
  { key: 'revision', title: '修订', width: '70px', mono: true },
  { key: 'actions', title: '操作', width: '200px' },
]

const toolColumns: TableColumn[] = [
  { key: 'name', title: '名称' },
  { key: 'tools', title: '工具清单' },
  { key: 'status', title: '状态', width: '100px' },
  { key: 'revision', title: '修订', width: '70px', mono: true },
  { key: 'actions', title: '操作', width: '200px' },
]

const releaseColumns: TableColumn[] = [
  { key: 'version', title: '版本', width: '70px', mono: true },
  { key: 'status', title: '状态', width: '110px' },
  { key: 'published_at', title: '发布时间', width: '170px', mono: true },
  { key: 'published_by', title: '发布人', width: '110px' },
  { key: 'actions', title: '操作', width: '140px' },
]

/* ---------- 配置草稿 ---------- */
const configOpen = ref(false)
const configEditing = ref<AssistantConfigDto | null>(null)
const configBusy = ref(false)
const configError = ref('')
const configForm = reactive({
  name: '',
  routes: '{\n  "QA": "ROUTE_QA",\n  "RCA": "ROUTE_RCA"\n}',
  ksIds: [] as number[],
  assetScopeId: '',
  ruleSetId: '',
  toolSetId: '',
  tools: '{\n  "knowledge.search": true\n}',
  promptRef: '',
})

const activeScopes = computed(() => scopes.value.filter((s) => s.status === 'ACTIVE'))
const activeToolSets = computed(() => toolSets.value.filter((t) => t.status === 'ACTIVE'))

/* ---------- M4-16 发布可视化：模型路由选择器 + 工具开关 + 发布检查 ---------- */
const advancedJson = ref(false)
const routeRows = ref<Array<{ capability: string; routeKey: string }>>([])
const toolToggles = ref<Array<{ name: string; enabled: boolean }>>([])
const extraTool = ref('')
const DEFAULT_CAPABILITIES = ['QA', 'RCA']

const routeCapabilities = computed(() => {
  const values = new Set<string>(DEFAULT_CAPABILITIES)
  for (const key of Object.keys(configEditing.value?.capability_routes ?? {})) {
    values.add(key)
  }
  for (const row of routeRows.value) {
    if (row.capability) values.add(row.capability)
  }
  for (const route of modelRoutes.value) {
    const capability = String(route.capability ?? '')
    if (capability) values.add(capability)
  }
  return [...values]
})

function routesFor(capability: string): Array<Record<string, any>> {
  return modelRoutes.value.filter(
    (route) => String(route.capability ?? '') === capability)
}

function refreshTools(existing: Record<string, unknown>): void {
  const values = new Map<string, boolean>()
  for (const [name, enabled] of Object.entries(existing)) {
    values.set(name, enabled !== false)
  }
  const selected = toolSets.value.find(
    (item) => String(item.tool_set_id) === configForm.toolSetId)
  for (const name of selected?.tools ?? []) {
    if (!values.has(name)) values.set(name, true)
  }
  for (const item of toolToggles.value) {
    if (!values.has(item.name)) values.set(item.name, item.enabled)
  }
  toolToggles.value = [...values.entries()].map(([name, enabled]) => ({ name, enabled }))
}

function syncVisualFromForm(
  routes: Record<string, unknown>, tools: Record<string, unknown>,
): void {
  routeRows.value = Object.entries(routes).map(([capability, routeKey]) => ({
    capability,
    routeKey: String(routeKey),
  }))
  refreshTools(tools)
}

function routesFromVisual(): Record<string, string> {
  const out: Record<string, string> = {}
  for (const row of routeRows.value) {
    const capability = row.capability.trim()
    const routeKey = row.routeKey.trim()
    if (capability && routeKey) out[capability] = routeKey
  }
  return out
}

function toolsFromVisual(): Record<string, boolean> {
  return Object.fromEntries(
    toolToggles.value.map((item) => [item.name, item.enabled]))
}

function addRoute(): void {
  routeRows.value.push({
    capability: routeCapabilities.value[0] ?? 'QA',
    routeKey: '',
  })
}

function addTool(): void {
  const name = extraTool.value.trim()
  if (!name) return
  if (!toolToggles.value.some((item) => item.name === name)) {
    toolToggles.value.push({ name, enabled: true })
  }
  extraTool.value = ''
}

/* 未加入开关列表的工具（下拉追加，避免手敲工具码）。 */
const extraToolOptions = computed(() =>
  TOOL_OPTIONS.filter(
    (item) => !toolToggles.value.some((row) => row.name === item.code),
  ),
)

function toggleAdvanced(): void {
  configError.value = ''
  if (advancedJson.value) {
    try {
      const routes = parseJson(configForm.routes, 'capability_routes')
      const tools = parseJson(configForm.tools, 'tool_enabled')
      syncVisualFromForm(routes, tools)
      advancedJson.value = false
    } catch (e) {
      configError.value = message(e, 'JSON 解析失败')
    }
    return
  }
  configForm.routes = JSON.stringify(routesFromVisual(), null, 2)
  configForm.tools = JSON.stringify(toolsFromVisual(), null, 2)
  advancedJson.value = true
}

watch(() => configForm.toolSetId, () => {
  if (advancedJson.value) return
  refreshTools(Object.fromEntries(
    toolToggles.value.map((item) => [item.name, item.enabled])))
})

function openCreate(): void {
  configEditing.value = null
  configForm.name = ''
  configForm.routes = '{\n  "QA": "ROUTE_QA",\n  "RCA": "ROUTE_RCA"\n}'
  configForm.ksIds = []
  configForm.assetScopeId = ''
  configForm.ruleSetId = ''
  configForm.toolSetId = ''
  configForm.tools = '{\n  "knowledge.search": true\n}'
  configForm.promptRef = ''
  configError.value = ''
  advancedJson.value = false
  routeRows.value = DEFAULT_CAPABILITIES.map((capability) => ({
    capability,
    routeKey: String(routesFor(capability)[0]?.routeKey ?? ''),
  }))
  toolToggles.value = [{ name: 'knowledge.search', enabled: true }]
  configOpen.value = true
}

function openEdit(row: AssistantConfigDto): void {
  configEditing.value = row
  configForm.name = row.name
  configForm.routes = JSON.stringify(row.capability_routes || {}, null, 2)
  configForm.ksIds = [...row.knowledge_set_ids]
  configForm.assetScopeId = row.asset_scope_id == null ? '' : String(row.asset_scope_id)
  configForm.ruleSetId = row.rule_set_id == null ? '' : String(row.rule_set_id)
  configForm.toolSetId = row.tool_set_id == null ? '' : String(row.tool_set_id)
  configForm.tools = JSON.stringify(row.tool_enabled || {}, null, 2)
  configForm.promptRef = row.prompt_template_ref ?? ''
  configError.value = ''
  advancedJson.value = false
  toolToggles.value = []
  syncVisualFromForm(row.capability_routes || {}, row.tool_enabled || {})
  configOpen.value = true
}

function optionalId(raw: string): number | null {
  const value = Number(raw.trim())
  return Number.isInteger(value) && value > 0 ? value : null
}

async function saveConfigDraft(): Promise<void> {
  configError.value = ''
  if (!configForm.name.trim()) {
    configError.value = '名称必填'
    return
  }
  let routes: Record<string, string>
  let tools: Record<string, unknown>
  try {
    if (advancedJson.value) {
      const rawRoutes = parseJson(configForm.routes, 'capability_routes')
      routes = Object.fromEntries(
        Object.entries(rawRoutes).map(([k, v]) => [k, String(v)]),
      )
      tools = parseJson(configForm.tools, 'tool_enabled')
    } else {
      for (const row of routeRows.value) {
        if (row.capability.trim() && !row.routeKey.trim()) {
          configError.value = `能力 ${row.capability} 尚未选择路由`
          return
        }
      }
      routes = routesFromVisual()
      if (Object.keys(routes).length === 0) {
        configError.value = '至少配置一条能力路由'
        return
      }
      tools = toolsFromVisual()
    }
  } catch (e) {
    configError.value = message(e, 'JSON 解析失败')
    return
  }
  configBusy.value = true
  try {
    const saved = await saveAssistantConfig({
      name: configForm.name.trim(),
      capability_routes: routes,
      knowledge_set_ids: [...configForm.ksIds],
      asset_scope_id: optionalId(configForm.assetScopeId),
      rule_set_id: optionalId(configForm.ruleSetId),
      tool_set_id: optionalId(configForm.toolSetId),
      tool_enabled: tools,
      prompt_template_ref: configForm.promptRef.trim() || null,
      config_id: configEditing.value ? configEditing.value.config_id : null,
      expected_revision: configEditing.value ? configEditing.value.revision : null,
    })
    toast.success(`草稿已保存：#${saved.config_id}（修订 ${saved.revision}）`)
    configOpen.value = false
    panelVersion.value += 1
    await loadAll()
  } catch (e) {
    configError.value = message(e, '保存失败')
  } finally {
    configBusy.value = false
  }
}

/* ---------- 发布检查 ---------- */
const publishOpen = ref(false)
const publishTarget = ref<AssistantConfigDto | null>(null)

const publishChecklist = computed(() => {
  const row = publishTarget.value
  if (!row) return []
  const items: Array<{ label: string; ok: boolean; optional?: boolean; detail: string }> = []
  items.push({
    label: '配置名称', ok: Boolean(row.name?.trim()), detail: row.name || '未命名',
  })
  const routes = Object.entries(row.capability_routes || {})
  items.push({
    label: '能力路由',
    ok: routes.length > 0,
    detail: routes.map(([capability, routeKey]) => `${capability} → ${routeKey}`).join('；')
      || '未配置',
  })
  for (const [capability, routeKey] of routes) {
    const route = modelRoutes.value.find(
      (item) => String(item.routeKey) === String(routeKey)
        && String(item.capability) === capability)
    items.push({
      label: `路由 · ${capability}`,
      ok: Boolean(route && route.enabled),
      detail: route
        ? `${String(route.modelName ?? '—')}（${String(route.provider ?? '—')}）${route.enabled ? '启用' : '停用'}`
        : `未找到路由 ${routeKey}`,
    })
  }
  if (row.asset_scope_id != null) {
    const scope = scopes.value.find((item) => item.scope_id === row.asset_scope_id)
    items.push({
      label: '资产范围',
      ok: scope?.status === 'ACTIVE',
      detail: scope ? `${scope.name}（${scope.status}）` : `#${row.asset_scope_id} 不存在`,
    })
  }
  if (row.tool_set_id != null) {
    const set = toolSets.value.find((item) => item.tool_set_id === row.tool_set_id)
    items.push({
      label: '工具集',
      ok: set?.status === 'ACTIVE',
      detail: set ? `${set.name}（${set.status}）` : `#${row.tool_set_id} 不存在`,
    })
  }
  items.push({
    label: '知识集',
    ok: row.knowledge_set_ids.length > 0,
    optional: true,
    detail: row.knowledge_set_ids.length
      ? `${row.knowledge_set_ids.length} 个`
      : '未挂载（问答仅走指标/拓扑工具）',
  })
  if (row.prompt_template_ref) {
    items.push({ label: '提示词模板', ok: true, detail: row.prompt_template_ref })
  }
  return items
})

const publishBlocked = computed(
  () => publishChecklist.value.some((item) => !item.ok && !item.optional))

function openPublish(row: AssistantConfigDto): void {
  publishTarget.value = row
  publishOpen.value = true
}

async function doPublish(): Promise<void> {
  const row = publishTarget.value
  if (!row) return
  actingId.value = row.config_id
  try {
    const out = await publishAssistantConfig(row.config_id)
    toast.success(`已发布 v${out.release.version}，线上指针已切换`)
    publishOpen.value = false
    panelVersion.value += 1
    await loadAll()
  } catch (e) {
    error.value = message(e, '发布失败')
  } finally {
    actingId.value = null
  }
}

/* ---------- 历史版本与回滚 ---------- */
const releaseOpen = ref(false)
const releaseTarget = ref<AssistantConfigDto | null>(null)
const releases = ref<ReleaseRowDto[]>([])
const releaseError = ref('')
const rollingId = ref<number | null>(null)

async function openReleases(row: AssistantConfigDto): Promise<void> {
  releaseTarget.value = row
  releases.value = []
  releaseError.value = ''
  releaseOpen.value = true
  await loadReleases()
}

async function loadReleases(): Promise<void> {
  if (!releaseTarget.value) return
  releaseError.value = ''
  try {
    releases.value = await fetchAssistantReleases(releaseTarget.value.config_id)
  } catch (e) {
    releaseError.value = message(e, '历史版本加载失败')
  }
}

async function doRollback(row: ReleaseRowDto): Promise<void> {
  if (!releaseTarget.value) return
  if (!window.confirm(`确认回滚到 v${row.version}？指针立即切换，历史不改写。`)) return
  rollingId.value = row.release_id
  try {
    const out = await rollbackAssistantConfig(releaseTarget.value.config_id, row.release_id)
    toast.success(`已回滚：线上 v${row.version}（原 ${out.rollback.previous_release_id}）`)
    panelVersion.value += 1
    await Promise.all([loadReleases(), loadAll()])
  } catch (e) {
    releaseError.value = message(e, '回滚失败')
  } finally {
    rollingId.value = null
  }
}

/* ---------- 资产范围 ---------- */
const scopeOpen = ref(false)
const scopeEditing = ref<AssetScopeDto | null>(null)
const scopeBusy = ref(false)
const scopeError = ref('')
const scopeForm = reactive({ name: '', business: '', environments: '', assetIds: [] as number[] })

function openScopeCreate(): void {
  scopeEditing.value = null
  scopeForm.name = ''
  scopeForm.business = ''
  scopeForm.environments = ''
  scopeForm.assetIds = []
  scopeError.value = ''
  scopeOpen.value = true
}

function openScopeEdit(row: AssetScopeDto): void {
  scopeEditing.value = row
  scopeForm.name = row.name
  scopeForm.business = row.business ?? ''
  scopeForm.environments = row.environments.join(',')
  scopeForm.assetIds = [...row.asset_ids]
  scopeError.value = ''
  scopeOpen.value = true
}

async function saveScope(): Promise<void> {
  scopeError.value = ''
  if (!scopeForm.name.trim()) {
    scopeError.value = '名称必填'
    return
  }
  const body = {
    name: scopeForm.name.trim(),
    business: scopeForm.business.trim() || null,
    environments: parseList(scopeForm.environments),
    asset_ids: [...scopeForm.assetIds],
  }
  scopeBusy.value = true
  try {
    if (scopeEditing.value) {
      await updateAssetScope(scopeEditing.value.scope_id, {
        ...body,
        expected_revision: scopeEditing.value.revision,
      })
      toast.success('资产范围已更新')
    } else {
      await createAssetScope(body)
      toast.success('资产范围已创建')
    }
    scopeOpen.value = false
    await loadAll()
  } catch (e) {
    scopeError.value = message(e, '保存失败')
  } finally {
    scopeBusy.value = false
  }
}

async function toggleScope(row: AssetScopeDto): Promise<void> {
  try {
    const next = row.status === 'ACTIVE' ? 'DISABLED' : 'ACTIVE'
    await updateAssetScope(row.scope_id, {
      status: next,
      expected_revision: row.revision,
    })
    toast.success(`资产范围已${next === 'ACTIVE' ? '启用' : '停用'}`)
    await loadAll()
  } catch (e) {
    error.value = message(e, '启停失败')
  }
}

/* ---------- 工具集 ---------- */
const toolOpen = ref(false)
const toolEditing = ref<ToolSetDto | null>(null)
const toolBusy = ref(false)
const toolError = ref('')
const toolForm = reactive({ name: '', tools: [] as string[] })

/* 工具勾选：BaseCheckList 用数字 id，映射回英文工具码。 */
const toolPickOptions = computed(() =>
  TOOL_OPTIONS.map((item, index) => ({
    id: index,
    label: item.label,
    hint: item.code,
  })),
)
const toolPickIds = computed<number[]>({
  get: () => TOOL_OPTIONS
    .map((item, index) => (toolForm.tools.includes(item.code) ? index : -1))
    .filter((index) => index >= 0),
  set: (ids) => {
    toolForm.tools = ids
      .map((id) => TOOL_OPTIONS[id]?.code)
      .filter((code): code is string => Boolean(code))
  },
})

function openToolCreate(): void {
  toolEditing.value = null
  toolForm.name = ''
  toolForm.tools = ['knowledge.search']
  toolError.value = ''
  toolOpen.value = true
}

function openToolEdit(row: ToolSetDto): void {
  toolEditing.value = row
  toolForm.name = row.name
  toolForm.tools = [...row.tools]
  toolError.value = ''
  toolOpen.value = true
}

async function saveToolSet(): Promise<void> {
  toolError.value = ''
  if (!toolForm.name.trim()) {
    toolError.value = '名称必填'
    return
  }
  if (!toolForm.tools.length) {
    toolError.value = '请至少勾选一个工具'
    return
  }
  const body = { name: toolForm.name.trim(), tools: [...toolForm.tools] }
  toolBusy.value = true
  try {
    if (toolEditing.value) {
      await updateToolSet(toolEditing.value.tool_set_id, {
        ...body,
        expected_revision: toolEditing.value.revision,
      })
      toast.success('工具集已更新')
    } else {
      await createToolSet(body)
      toast.success('工具集已创建')
    }
    toolOpen.value = false
    await loadAll()
  } catch (e) {
    toolError.value = message(e, '保存失败')
  } finally {
    toolBusy.value = false
  }
}

async function toggleToolSet(row: ToolSetDto): Promise<void> {
  try {
    const next = row.status === 'ACTIVE' ? 'DISABLED' : 'ACTIVE'
    await updateToolSet(row.tool_set_id, {
      status: next,
      expected_revision: row.revision,
    })
    toast.success(`工具集已${next === 'ACTIVE' ? '启用' : '停用'}`)
    await loadAll()
  } catch (e) {
    error.value = message(e, '启停失败')
  }
}
</script>

<template>
  <div class="configs">
    <header class="page-head">
      <div>
        <p class="page-kicker">业务配置 · 智能体</p>
        <h2 class="page-title">智能体配置</h2>
        <p class="hint">
          六类对象引用：资产范围 / 规则集 / 工具集 / 知识集 / 模型路由 / 提示词模板。
          草稿保存用 expected_revision 做 CAS；发布生成不可变快照并切换活动指针，
          回滚只切指针、不改历史。
        </p>
        <p class="hint">
          对话策略（记忆、短期窗口、摘要）与长期预设在下方「配置列表」之后维护；
          历史对话页只查看记录与生效策略。
        </p>
        <p class="hint mono">{{ activeSummary }}</p>
      </div>
      <BaseButton type="primary" @click="openCreate">新建配置</BaseButton>
    </header>

    <ErrorState v-if="error" :text="error" @retry="loadAll" />
    <template v-else>
      <section class="card">
        <header class="card-head">
          <h3 class="card-title">配置列表</h3>
        </header>
        <BaseTable :columns="configColumns" :rows="configs" row-key="config_id" :loading="loading">
          <template #cell-status="{ value }">
            <StatusTag :tone="tone(String(value))" :text="labelOf(COMMON_STATUS_LABELS, value)" />
          </template>
          <template #cell-asset_scope_id="{ value }">
            {{ scopeName(value as number | null) }}
          </template>
          <template #cell-tool_set_id="{ value }">
            {{ toolSetName(value as number | null) }}
          </template>
          <template #cell-knowledge_set_ids="{ value }">
            <span class="mono">{{ (value as number[] | undefined)?.join(',') || '—' }}</span>
          </template>
          <template #cell-actions="{ row }">
            <div class="row-actions">
              <BaseButton @click="openEdit(row as AssistantConfigDto)">编辑</BaseButton>
              <BaseButton
                :loading="actingId === (row as AssistantConfigDto).config_id"
                @click="openPublish(row as AssistantConfigDto)"
              >
                发布
              </BaseButton>
              <BaseButton @click="openReleases(row as AssistantConfigDto)">历史</BaseButton>
            </div>
          </template>
          <template #empty>
            <EmptyState text="暂无智能体配置，先新建草稿" />
          </template>
        </BaseTable>
      </section>

      <!-- 对话策略与长期偏好：原「对话管理」页并入，历史对话页只保留记录 -->
      <ConversationPolicyPanel :version="panelVersion" />
      <UserPreferencePanel />

      <section class="card">
        <header class="card-head">
          <div>
            <h3 class="card-title">资产范围</h3>
            <p class="hint">业务 / 环境 / 资产清单；被配置引用后发布时冻结进快照。</p>
          </div>
          <BaseButton type="primary" @click="openScopeCreate">新建资产范围</BaseButton>
        </header>
        <BaseTable :columns="scopeColumns" :rows="scopes" row-key="scope_id">
          <template #cell-business="{ value }">{{ value || '—' }}</template>
          <template #cell-environments="{ value }">
            <span class="mono">{{ (value as string[] | undefined)?.join(',') || '—' }}</span>
          </template>
          <template #cell-asset_ids="{ value }">
            <span class="mono">{{ (value as number[] | undefined)?.join(',') || '—' }}</span>
          </template>
          <template #cell-status="{ value }">
            <StatusTag :tone="tone(String(value))" :text="labelOf(COMMON_STATUS_LABELS, value)" />
          </template>
          <template #cell-actions="{ row }">
            <div class="row-actions">
              <BaseButton @click="openScopeEdit(row as AssetScopeDto)">编辑</BaseButton>
              <BaseButton @click="toggleScope(row as AssetScopeDto)">
                {{ (row as AssetScopeDto).status === 'ACTIVE' ? '停用' : '启用' }}
              </BaseButton>
            </div>
          </template>
          <template #empty>
            <EmptyState text="尚未配置资产范围" />
          </template>
        </BaseTable>
      </section>

      <section class="card">
        <header class="card-head">
          <div>
            <h3 class="card-title">工具集</h3>
            <p class="hint">智能体可用工具清单（如 knowledge.search / metric.query）。</p>
          </div>
          <BaseButton type="primary" @click="openToolCreate">新建工具集</BaseButton>
        </header>
        <BaseTable :columns="toolColumns" :rows="toolSets" row-key="tool_set_id">
          <template #cell-tools="{ value }">
            <span class="tool-names">
              {{ ((value as string[] | undefined) ?? []).map((c) => toolLabel(c)).join('、') || '—' }}
            </span>
          </template>
          <template #cell-status="{ value }">
            <StatusTag :tone="tone(String(value))" :text="labelOf(COMMON_STATUS_LABELS, value)" />
          </template>
          <template #cell-actions="{ row }">
            <div class="row-actions">
              <BaseButton @click="openToolEdit(row as ToolSetDto)">编辑</BaseButton>
              <BaseButton @click="toggleToolSet(row as ToolSetDto)">
                {{ (row as ToolSetDto).status === 'ACTIVE' ? '停用' : '启用' }}
              </BaseButton>
            </div>
          </template>
          <template #empty>
            <EmptyState text="尚未配置工具集" />
          </template>
        </BaseTable>
      </section>
    </template>

    <!-- 配置草稿 -->
    <BaseDrawer
      v-model:open="configOpen"
      :title="configEditing ? `编辑配置 · ${configEditing.name}` : '新建智能体配置'"
      :width="680"
    >
      <div class="form">
        <BaseInput v-model="configForm.name" label="名称" placeholder="运维问答助手" />

        <section class="subform">
          <header class="subform-head">
            <span class="label">模型路由 capability_routes</span>
            <BaseButton @click="toggleAdvanced">
              {{ advancedJson ? '切换可视化' : '高级 JSON' }}
            </BaseButton>
          </header>
          <template v-if="!advancedJson">
            <div v-for="(row, index) in routeRows" :key="index" class="route-row">
              <select v-model="row.capability">
                <option v-for="cap in routeCapabilities" :key="cap" :value="cap">{{ cap }}</option>
              </select>
              <select v-model="row.routeKey">
                <option value="">未选择路由</option>
                <option
                  v-for="route in routesFor(row.capability)"
                  :key="String(route.routeId)"
                  :value="String(route.routeKey)"
                >
                  {{ route.routeKey }} · {{ route.modelName ?? '—' }}{{ route.enabled ? '' : '（停用）' }}
                </option>
              </select>
              <BaseButton type="danger" @click="routeRows.splice(index, 1)">移除</BaseButton>
            </div>
            <BaseButton @click="addRoute">添加能力路由</BaseButton>
            <p class="hint">路由选项来自模型配置；未出现在列表的能力可先在模型配置页创建路由。</p>
          </template>
          <textarea v-else v-model="configForm.routes" rows="4" class="area mono" />
        </section>
        <div class="field">
          <span class="label">知识库（可多选）</span>
          <BaseCheckList
            v-model="configForm.ksIds"
            :options="ksOptions"
            :loading="loading"
            empty-text="还没有知识库，请先到「知识库配置」创建并上传文档"
            search-placeholder="搜索知识库名称或分类"
          />
          <span class="hint">对话只检索这里勾选的知识库；改动后需重新发布才会生效。</span>
        </div>
        <label class="field">
          <span class="label">资产范围</span>
          <select v-model="configForm.assetScopeId">
            <option value="">（不引用）</option>
            <option v-for="s in activeScopes" :key="s.scope_id" :value="String(s.scope_id)">
              {{ s.name }} · {{ s.business || '未分业务' }}
            </option>
          </select>
        </label>
        <label class="field">
          <span class="label">规则集（可选）</span>
          <select v-model="configForm.ruleSetId">
            <option value="">（不引用）</option>
            <option v-for="rs in ruleSets" :key="rs.rule_set_id" :value="String(rs.rule_set_id)">
              {{ rs.name }} · {{ rs.version_count }} 个版本
            </option>
            <option
              v-if="configForm.ruleSetId && !ruleSets.some((r) => String(r.rule_set_id) === configForm.ruleSetId)"
              :value="configForm.ruleSetId"
            >
              #{{ configForm.ruleSetId }}（已不存在，请重新选择）
            </option>
          </select>
          <span class="hint">规则集来自「规则构建」；留空表示不引用。</span>
        </label>
        <label class="field">
          <span class="label">工具集</span>
          <select v-model="configForm.toolSetId">
            <option value="">（不引用）</option>
            <option v-for="t in activeToolSets" :key="t.tool_set_id" :value="String(t.tool_set_id)">
              {{ t.name }} · {{ t.tools.length }} 个工具
            </option>
          </select>
        </label>
        <section class="subform">
          <header class="subform-head">
            <span class="label">工具开关 tool_enabled</span>
            <span class="hint">按工具集自动列出；保存为布尔映射</span>
          </header>
          <template v-if="!advancedJson">
            <div v-if="toolToggles.length" class="toggle-grid">
              <label v-for="tool in toolToggles" :key="tool.name" class="toggle-row">
                <input v-model="tool.enabled" type="checkbox" />
                <span>{{ toolLabel(tool.name) }}</span>
                <span class="tool-code">{{ tool.name }}</span>
                <em>{{ tool.enabled ? '启用' : '停用' }}</em>
              </label>
            </div>
            <p v-else class="hint">当前未选择工具集；可从下方下拉追加工具。</p>
            <div class="add-row">
              <select v-model="extraTool">
                <option value="">选择要追加的工具…</option>
                <option v-for="item in extraToolOptions" :key="item.code" :value="item.code">
                  {{ item.label }}（{{ item.code }}）
                </option>
              </select>
              <BaseButton :disabled="!extraTool" @click="addTool">添加工具</BaseButton>
            </div>
          </template>
          <textarea v-else v-model="configForm.tools" rows="4" class="area mono" />
        </section>
        <BaseInput
          v-model="configForm.promptRef"
          label="提示词模板引用（name / name:version / prompt_id）"
          placeholder="ops_qa:3"
        />
        <p class="hint">
          引用的资产范围/工具集须为启用状态；规则集与提示词模板在发布时再校验存在性。
          {{ configEditing ? `当前修订 ${configEditing.revision}，保存时按 CAS 校验。` : '' }}
        </p>
        <p v-if="configError" class="err" role="alert">{{ configError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="configOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="configBusy" @click="saveConfigDraft">
          保存草稿
        </BaseButton>
      </template>
    </BaseDrawer>

    <!-- 发布检查 -->
    <BaseDrawer
      v-model:open="publishOpen"
      :title="publishTarget ? `发布检查 · ${publishTarget.name}` : '发布检查'"
      :width="560"
    >
      <div class="checklist">
        <div
          v-for="(item, index) in publishChecklist"
          :key="index"
          class="check-row"
          :class="{ 'is-block': !item.ok && !item.optional, 'is-warn': !item.ok && item.optional }"
        >
          <StatusTag
            :tone="item.ok ? 'ok' : item.optional ? 'warning' : 'critical'"
            :text="item.ok ? '通过' : item.optional ? '提示' : '阻断'"
          />
          <div class="check-body">
            <strong>{{ item.label }}</strong>
            <p class="hint">{{ item.detail }}</p>
          </div>
        </div>
      </div>
      <p v-if="publishBlocked" class="err">
        存在阻断项；建议先修正。后端发布时仍会做最终校验，失败会返回具体原因。
      </p>
      <p v-else class="hint">
        发布将生成不可变快照并切换线上指针；回滚只切指针、不改历史。
      </p>
      <template #footer>
        <BaseButton @click="publishOpen = false">取消</BaseButton>
        <BaseButton
          type="primary"
          :disabled="publishBlocked"
          :loading="actingId === publishTarget?.config_id"
          @click="doPublish"
        >
          确认发布
        </BaseButton>
      </template>
    </BaseDrawer>

    <!-- 历史版本 / 回滚 -->
    <BaseDrawer
      v-model:open="releaseOpen"
      :title="releaseTarget ? `发布历史 · ${releaseTarget.name}` : '发布历史'"
      :width="720"
    >
      <ErrorState v-if="releaseError" :text="releaseError" @retry="loadReleases" />
      <BaseTable v-else :columns="releaseColumns" :rows="releases" row-key="release_id">
        <template #cell-status="{ value, row }">
          <StatusTag
            :tone="tone(String(value))"
            :text="(row as ReleaseRowDto).is_active
              ? `${labelOf(RELEASE_STATUS_LABELS, value)} · 线上`
              : labelOf(RELEASE_STATUS_LABELS, value)"
          />
        </template>
        <template #cell-published_at="{ value }">
          <span class="mono">{{ fmt(value as string | null) }}</span>
        </template>
        <template #cell-actions="{ row }">
          <BaseButton
            v-if="!(row as ReleaseRowDto).is_active"
            :loading="rollingId === (row as ReleaseRowDto).release_id"
            @click="doRollback(row as ReleaseRowDto)"
          >
            回滚到此版本
          </BaseButton>
          <span v-else class="hint">当前线上</span>
        </template>
        <template #empty>
          <EmptyState text="该配置尚未发布过" />
        </template>
      </BaseTable>
      <template #footer>
        <BaseButton @click="releaseOpen = false">关闭</BaseButton>
      </template>
    </BaseDrawer>

    <!-- 资产范围 -->
    <BaseDrawer
      v-model:open="scopeOpen"
      :title="scopeEditing ? `编辑资产范围 · ${scopeEditing.name}` : '新建资产范围'"
      :width="560"
    >
      <div class="form">
        <BaseInput v-model="scopeForm.name" label="名称" placeholder="订单中心-生产" />
        <BaseInput v-model="scopeForm.business" label="业务（可选）" placeholder="订单中心" />
        <BaseInput v-model="scopeForm.environments" label="环境（逗号分隔）" placeholder="prod,uat" />
        <div class="field">
          <span class="label">资产清单（可多选）</span>
          <BaseCheckList
            v-model="scopeForm.assetIds"
            :options="assetOptions"
            :loading="loading"
            empty-text="还没有登记资产；可留空，运行时按业务/环境匹配"
            search-placeholder="搜索资产名称或编号"
          />
          <span class="hint">选中资产会展开为逐资产授权；留空则只按业务/环境生效。</span>
        </div>
        <p v-if="scopeError" class="err" role="alert">{{ scopeError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="scopeOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="scopeBusy" @click="saveScope">保存</BaseButton>
      </template>
    </BaseDrawer>

    <!-- 工具集 -->
    <BaseDrawer
      v-model:open="toolOpen"
      :title="toolEditing ? `编辑工具集 · ${toolEditing.name}` : '新建工具集'"
      :width="560"
    >
      <div class="form">
        <BaseInput v-model="toolForm.name" label="名称" placeholder="排障只读工具" />
        <div class="field">
          <span class="label">可用工具（勾选）</span>
          <BaseCheckList
            v-model="toolPickIds"
            :options="toolPickOptions"
            search-placeholder="搜索工具名称"
          />
          <span class="hint">只读工具，勾选后智能体才能调用；工具码随提交自动带上，无需手填。</span>
        </div>
        <p v-if="toolError" class="err" role="alert">{{ toolError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="toolOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="toolBusy" @click="saveToolSet">保存</BaseButton>
      </template>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.configs {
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
.card {
  border: 1px solid var(--line-strong);
  border-radius: 16px;
  padding: 16px 18px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.035), rgba(255, 255, 255, 0) 32%), rgba(14, 19, 23, 0.58);
  box-shadow: var(--edge), var(--e1);
  background-clip: padding-box;
}
.card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 10px;
}
.card-title {
  margin: 0 0 4px;
  font-size: 14px;
  font-weight: 620;
  letter-spacing: -0.01em;
}
.hint {
  color: var(--txt-3);
  font-size: 11.5px;
  line-height: 1.65;
  margin: 5px 0 0;
  max-width: 880px;
}
.form {
  display: flex;
  flex-direction: column;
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
.field select,
.area {
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 7px 10px;
  font: 12px/1.5 var(--font-mono);
  background: rgba(0, 0, 0, 0.24);
  color: var(--txt);
}
.row-actions {
  display: flex;
  gap: 6px;
  flex-wrap: nowrap;
}
.err {
  color: var(--sev);
  font-size: 12px;
}
.mono {
  font-family: var(--font-mono);
  font-size: 12px;
}
.subform {
  display: flex;
  flex-direction: column;
  gap: 8px;
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 12px;
  background: rgba(0, 0, 0, 0.14);
}
.subform-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.route-row {
  display: grid;
  grid-template-columns: 120px 1fr auto;
  gap: 8px;
  align-items: center;
}
.route-row select {
  height: 34px;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 0 10px;
  background: rgba(0, 0, 0, 0.24);
  color: var(--txt);
  font-size: 12.5px;
}
.toggle-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px 12px;
}
.toggle-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}
.toggle-row em {
  font-style: normal;
  color: var(--txt-3);
}
.toggle-row .tool-code {
  color: var(--txt-3);
  font-family: var(--font-mono);
  font-size: 11px;
}
.tool-names { font-size: 12.5px; }
.add-row {
  display: flex;
  gap: 8px;
  align-items: flex-end;
}
.add-row select {
  flex: 1;
  height: 34px;
  padding: 0 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: rgba(0, 0, 0, 0.24);
  color: var(--txt);
  font-size: 12.5px;
}
.checklist {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.check-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 10px 12px;
  background: rgba(255, 255, 255, 0.02);
}
.check-row.is-block {
  border-color: rgba(229, 88, 88, 0.5);
}
.check-row.is-warn {
  border-color: rgba(230, 180, 80, 0.5);
}
.check-body {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.check-body strong {
  font-size: 12.5px;
}
</style>
