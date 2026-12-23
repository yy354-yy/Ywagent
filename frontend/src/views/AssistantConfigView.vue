<script setup lang="ts">
import MoreDots from '@/components/ui/MoreDots.vue'
/* 智能体配置工作台：三栏（对象列表 + 类别导航 / 配置表单 / 只读概览）。
 * 只重构前端展示与交互：仍调用既有接口、字段与顺序——
 * 配置草稿 PUT /assistant/config（全量字段 + expected_revision CAS）、
 * 发布 POST /assistant/publish、回滚、工具集与用户偏好均保持原有契约。
 * 后端：core/api/v1/assistant.py + core/modules/assistant/service.py
 * 响应与请求体按 raw snake_case 消费：capability_routes 的键（QA/RCA）不能被改写。 */
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { useToastStore } from '@/stores/toast'
import AgentSidebar, { type AgentNavSection } from '@/components/agent-config/AgentSidebar.vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import { isLight, toggleTheme } from '@/composables/usePearlTheme'
import PromptSection from '@/components/agent-config/PromptSection.vue'
import PolicySection from '@/components/agent-config/PolicySection.vue'
import OverviewPanel from '@/components/agent-config/OverviewPanel.vue'
import BaseCheckList from '@/components/ui/BaseCheckList.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseSwitch from '@/components/ui/BaseSwitch.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import { useActionConfirm } from '@/composables/useActionConfirm'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import UserPreferencePanel from '@/components/assistant/UserPreferencePanel.vue'
import FreeQueryPolicyPanel from '@/components/assistant/FreeQueryPolicyPanel.vue'
import {
  COMMON_STATUS_LABELS,
  RELEASE_STATUS_LABELS,
  TOOL_OPTIONS,
  labelOf,
  toolLabel,
} from '@/utils/labels'
import {
  createToolSet,
  deleteAssistantConfig,
  disableAssistantConfig,
  enableAssistantConfig,
  fetchAssistantActive,
  fetchAssistantConfigs,
  fetchAssistantReleases,
  fetchConversationPolicySchema,
  fetchKnowledgeSets,
  fetchModelRoutes,
  fetchRuleSets,
  fetchToolSets,
  publishAssistantConfig,
  rollbackAssistantConfig,
  saveAssistantConfig,
  updateToolSet,
} from '@/api/endpoints'
import type {
  AssistantConfigDto,
  ConversationPolicyDto,
  ConversationPolicySchemaDto,
  KnowledgeSetDto,
  ReleaseRowDto,
  RuleSetDto,
  ToolSetDto,
} from '@/api/types'

const toast = useToastStore()

/* ---------- 共享数据 ---------- */
const configs = ref<AssistantConfigDto[]>([])
const toolSets = ref<ToolSetDto[]>([])
const modelRoutes = ref<Array<Record<string, any>>>([])
const knowledgeSets = ref<KnowledgeSetDto[]>([])
const ruleSets = ref<RuleSetDto[]>([])
const active = ref<Record<string, unknown> | null>(null)
const loading = ref(false)
const error = ref('')

const tab = ref<'agents' | 'toolsets' | 'global' | 'prefs'>('agents')

const mainPane = ref<HTMLElement>()
const section = ref('basic')
const selectedId = ref<number | null>(null)
const overviewOpen = ref(false)
/* 目录（卡片列表）↔ 详情（三栏工作台）：与知识库页一致的进出方式。 */
const mode = ref<'list' | 'detail'>('list')
const agentFilter = ref('')
const deletingId = ref<number | null>(null)
const togglingStatusId = ref<number | null>(null)

const SECTIONS: AgentNavSection[] = [
  { key: 'basic', label: '基础配置', icon: 'basic', group: '智能体' },
  { key: 'prompts', label: '提示词', icon: 'prompts' },
  { key: 'routes', label: '模型路由', icon: 'routes' },
  { key: 'policy', label: '对话策略', icon: 'policy' },
  { key: 'rules', label: '规则集', icon: 'rules', group: '关联资源' },
  { key: 'tools', label: '工具集', icon: 'tools' },
  { key: 'knowledge', label: '知识集', icon: 'knowledge' },
  { key: 'releases', label: '版本记录', icon: 'releases', group: '发布管理' },
]

const editing = computed(() => tab.value === 'agents' && mode.value === 'detail')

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
    const [cfg, toolRows, routeList, act] = await Promise.all([
      fetchAssistantConfigs(),
      fetchToolSets(),
      fetchModelRoutes(),
      fetchAssistantActive(),
    ])
    configs.value = cfg
    toolSets.value = toolRows
    modelRoutes.value = routeList as Array<Record<string, any>>
    active.value = act
    // 选择器数据：单项失败不阻断页面（权限/空库时给出空列表）
    const [ksRows, rsRows] = await Promise.all([
      fetchKnowledgeSets().catch(() => [] as KnowledgeSetDto[]),
      fetchRuleSets().catch(() => [] as RuleSetDto[]),
    ])
    knowledgeSets.value = ksRows
    ruleSets.value = rsRows
  } catch (e) {
    error.value = message(e, '配置对象加载失败')
  } finally {
    loading.value = false
  }
}

/* ---------- 草稿 ---------- */
interface ConfigDraft {
  name: string
  routesText: string
  toolsText: string
  ksIds: number[]
  ruleSetId: string
  toolSetId: string
  templateRef: string
  promptOverrides: Record<string, string>
  policy: Record<string, boolean | number>
}

const draft = reactive<ConfigDraft>({
  name: '',
  routesText: '{}',
  toolsText: '{}',
  ksIds: [],
  ruleSetId: '',
  toolSetId: '',
  templateRef: '',
  promptOverrides: {},
  policy: {},
})
const isNew = ref(false)
const baseSnapshot = ref('')
const advancedJson = ref(false)
const routeRows = ref<Array<{ capability: string; routeKey: string }>>([])
const toolToggles = ref<Array<{ name: string; enabled: boolean }>>([])
const extraTool = ref('')
const schema = ref<ConversationPolicySchemaDto | null>(null)
const schemaLoading = ref(false)
const saving = ref(false)
const publishing = ref(false)
const actionError = ref('')

const selected = computed(
  () => configs.value.find((row) => row.config_id === selectedId.value) ?? null,
)

const filteredConfigs = computed(() => {
  const query = agentFilter.value.trim().toLowerCase()
  if (!query) return configs.value
  return configs.value.filter(
    (row) => row.name.toLowerCase().includes(query)
      || row.status.toLowerCase().includes(query),
  )
})

/* 卡片摘要：只聚合真实字段，不补默认值（未知显示 “—”，0 保留 0）。 */
function cardToolName(row: AssistantConfigDto): string {
  return row.tool_set_id == null ? '未绑定工具集' : toolSetName(row.tool_set_id)
}

function cardKnowledgeCount(row: AssistantConfigDto): number {
  return row.knowledge_set_ids?.length ?? 0
}

function canDelete(row: AssistantConfigDto): boolean {
  return row.status === 'DRAFT' || row.status === 'DISABLED'
}

const activeToolSets = computed(() => toolSets.value.filter((t) => t.status === 'ACTIVE'))

const ksOptions = computed(() =>
  knowledgeSets.value.map((ks) => ({
    id: ks.ksId,
    label: ks.name,
    hint: [ks.category || '未分类', `${ks.memberCount ?? 0} 篇`].join(' · '),
    disabled: ks.status !== 'ACTIVE',
  })),
)

function toolSetName(id: number | null): string {
  if (id == null) return '—'
  const row = toolSets.value.find((t) => t.tool_set_id === id)
  return row ? row.name : `#${id}`
}

const draftRuleName = computed(() => {
  const id = optionalId(draft.ruleSetId)
  if (id == null) return ''
  const row = ruleSets.value.find((r) => r.rule_set_id === id)
  return row ? row.name : `#${id}`
})

const draftToolName = computed(() => {
  const id = optionalId(draft.toolSetId)
  return id == null ? '' : toolSetName(id)
})

const activeSummary = computed(() => {
  if (!active.value) return '尚无线上发布版本（运行时走内置默认）'
  const name = String(active.value.name ?? '—')
  const version = String(active.value.release_version ?? '—')
  const tools = active.value.tool_set as Record<string, unknown> | null | undefined
  const toolsText = tools ? `${(tools.tools as string[] | undefined)?.length ?? 0} 个工具` : '—'
  return `线上 v${version} · ${name} · 工具集 ${toolsText}`
})

/* ---------- 能力路由 / 工具开关 ---------- */
const DEFAULT_CAPABILITIES = ['QA', 'RCA']

const routeCapabilities = computed(() => {
  const values = new Set<string>(DEFAULT_CAPABILITIES)
  for (const key of Object.keys(selected.value?.capability_routes ?? {})) values.add(key)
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
  /* 只有具备 route_key 的具名路由才能被显式绑定；平台默认路由 route_key=NULL，
   * 表示“按能力自动匹配”，由 ModelGateway.resolve 兜底（engine.py §resolve）。 */
  return modelRoutes.value.filter((route) => {
    const key = String(route.routeKey ?? '').trim().toLowerCase()
    return String(route.capability ?? '') === capability && key && key !== 'null'
  })
}

function refreshTools(existing: Record<string, unknown>): void {
  const values = new Map<string, boolean>()
  for (const [name, enabled] of Object.entries(existing)) {
    values.set(name, enabled !== false)
  }
  const toolSet = toolSets.value.find(
    (item) => String(item.tool_set_id) === draft.toolSetId)
  for (const name of toolSet?.tools ?? []) {
    if (!values.has(name)) values.set(name, true)
  }
  for (const item of toolToggles.value) {
    if (!values.has(item.name)) values.set(item.name, item.enabled)
  }
  toolToggles.value = [...values.entries()].map(([name, enabled]) => ({ name, enabled }))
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
  return Object.fromEntries(toolToggles.value.map((item) => [item.name, item.enabled]))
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

const extraToolOptions = computed(() =>
  TOOL_OPTIONS.filter((item) => !toolToggles.value.some((row) => row.name === item.code)),
)

/* 高级 JSON 与可视化互切：切回可视化时解析文本，解析失败保留编辑内容并提示。 */
function toggleAdvanced(): void {
  actionError.value = ''
  if (advancedJson.value) {
    try {
      const routes = parseJson(draft.routesText, 'capability_routes')
      const tools = parseJson(draft.toolsText, 'tool_enabled')
      routeRows.value = Object.entries(routes).map(([capability, routeKey]) => ({
        capability,
        routeKey: String(routeKey),
      }))
      toolToggles.value = Object.entries(tools).map(([name, enabled]) => ({
        name,
        enabled: enabled !== false,
      }))
      advancedJson.value = false
    } catch (e) {
      actionError.value = message(e, 'JSON 解析失败')
    }
    return
  }
  draft.routesText = JSON.stringify(routesFromVisual(), null, 2)
  draft.toolsText = JSON.stringify(toolsFromVisual(), null, 2)
  advancedJson.value = true
}

/* 仅在用户切换工具集时合并工具开关；载入草稿时不触发，避免刚打开就被判为未保存。 */
function onToolSetChange(): void {
  if (advancedJson.value) return
  refreshTools(toolsFromVisual())
}

/* ---------- 对话策略 ---------- */
function policyFrom(row: AssistantConfigDto | null): Record<string, boolean | number> {
  const out: Record<string, boolean | number> = {}
  const fields = schema.value?.fields ?? []
  if (!fields.length) {
    const raw = (row?.conversation_policy ?? {}) as unknown as Record<string, boolean | number>
    for (const [key, value] of Object.entries(raw)) out[key] = value
    return out
  }
  for (const field of fields) {
    const raw = row?.conversation_policy ? row.conversation_policy[field.key] : undefined
    out[field.key] = field.type === 'boolean'
      ? Boolean(raw ?? field.default)
      : Number(raw ?? field.default)
  }
  return out
}

function currentPolicy(): ConversationPolicyDto | null {
  const fields = schema.value?.fields ?? []
  if (!fields.length) {
    return Object.keys(draft.policy).length
      ? (draft.policy as unknown as ConversationPolicyDto)
      : null
  }
  const out: Record<string, boolean | number> = {}
  for (const field of fields) {
    out[field.key] = field.type === 'boolean'
      ? Boolean(draft.policy[field.key])
      : Number(draft.policy[field.key] ?? 0)
  }
  return out as unknown as ConversationPolicyDto
}

/* ---------- 脏检查 ---------- */
const customPrompts = computed(() => Object.fromEntries(
  Object.entries(draft.promptOverrides).filter(([, text]) => text.trim()).sort(([a], [b]) => a.localeCompare(b)),
))
const promptsAvailable = computed(() => isNew.value || selected.value?.prompt_overrides !== undefined)

function serializeDraft(): string {
  const routes = advancedJson.value
    ? draft.routesText
    : JSON.stringify(
      routeRows.value
        .map((row) => [row.capability.trim(), row.routeKey.trim()])
        .filter(([capability]) => capability),
    )
  const tools = advancedJson.value
    ? draft.toolsText
    : JSON.stringify(toolToggles.value.map((item) => [item.name, item.enabled]).sort())
  const policy = JSON.stringify(
    Object.keys(draft.policy).sort().map((key) => [key, draft.policy[key]]),
  )
  return JSON.stringify({
    name: draft.name,
    templateRef: draft.templateRef,
    prompts: customPrompts.value,
    routes,
    tools,
    policy,
    ks: [...draft.ksIds].sort((a, b) => a - b),
    rule: draft.ruleSetId,
    toolSet: draft.toolSetId,
  })
}

const dirty = computed(() => isNew.value || serializeDraft() !== baseSnapshot.value)

const statusText = computed(() => {
  if (actionError.value) return actionError.value
  if (saving.value) return '正在保存草稿…'
  if (publishing.value) return '正在发布…'
  if (isNew.value) return '新建配置尚未保存'
  if (dirty.value) return '存在未保存修改'
  return selected.value ? `已保存 · 修订 ${selected.value.revision}` : '未选择配置'
})

const statusTone = computed(() => {
  if (actionError.value) return 'danger'
  if (saving.value || publishing.value) return 'busy'
  if (isNew.value || dirty.value) return 'warn'
  return 'ok'
})

const canReset = computed(() => dirty.value && !saving.value && !publishing.value)
const canPublish = computed(
  () => Boolean(selected.value) && !dirty.value && !saving.value && !publishing.value,
)

/* ---------- 载入 / 切换 ---------- */
function defaultRoutes(): Record<string, string> {
  const out: Record<string, string> = {}
  for (const capability of DEFAULT_CAPABILITIES) {
    const first = routesFor(capability)[0]
    if (first) out[capability] = String(first.routeKey)
  }
  return out
}

function loadDraft(row: AssistantConfigDto | null): void {
  selectedId.value = row ? row.config_id : null
  isNew.value = !row
  advancedJson.value = false
  const routes = row?.capability_routes ?? defaultRoutes()
  const tools = row?.tool_enabled ?? { 'knowledge.search': true }
  draft.name = row?.name ?? ''
  draft.templateRef = row?.prompt_template_ref ?? ''
  draft.promptOverrides = { ...row?.prompt_overrides }
  draft.routesText = JSON.stringify(routes, null, 2)
  draft.toolsText = JSON.stringify(tools, null, 2)
  draft.ksIds = [...(row?.knowledge_set_ids ?? [])]
  draft.ruleSetId = row?.rule_set_id == null ? '' : String(row.rule_set_id)
  draft.toolSetId = row?.tool_set_id == null ? '' : String(row.tool_set_id)
  draft.policy = policyFrom(row)
  routeRows.value = Object.entries(routes).map(([capability, routeKey]) => ({
    capability,
    routeKey: String(routeKey),
  }))
  toolToggles.value = Object.entries(tools).map(([name, enabled]) => ({
    name,
    enabled: enabled !== false,
  }))
  extraTool.value = ''
  actionError.value = ''
  baseSnapshot.value = serializeDraft()
}

const ask = useActionConfirm()

function confirmDiscard() {
  return mode.value !== 'detail' || !dirty.value || ask(
    '放弃未保存的修改？', '放弃后将丢失本次修改。', '放弃修改', true, '继续编辑',
  )
}

async function requestSelect(id: number): Promise<void> {
  if (id === selectedId.value) return
  if (!(await confirmDiscard())) return
  const row = configs.value.find((item) => item.config_id === id)
  if (row) loadDraft(row)
}

/* 目录卡片 → 详情工作台 */
async function openConfig(id: number): Promise<void> {
  if (!(await confirmDiscard())) return
  const row = configs.value.find((item) => item.config_id === id)
  if (!row) return
  loadDraft(row)
  section.value = 'prompts'
  overviewOpen.value = false
  mode.value = 'detail'
}

async function backToList(): Promise<void> {
  if (!(await confirmDiscard())) return
  clearDraft()
  mode.value = 'list'
  actionError.value = ''
}

/* 清空选中且保持“干净”状态：用于删除当前对象后回到目录。 */
function clearDraft(): void {
  loadDraft(null)
  isNew.value = false
  baseSnapshot.value = serializeDraft()
}

async function removeConfig(row: AssistantConfigDto): Promise<void> {  if (!canDelete(row)) {
    toast.error(`「${row.name}」已上架，请先下架再删除。`)
    return
  }
  const detail = row.status === 'DISABLED'
    ? '该智能体已下架，删除后其发布版本与历史快照一并清除，不可恢复。'
    : '删除后不可恢复。'
  if (!(await ask(`删除智能体「${row.name}」？`, detail, '删除智能体', true))) return
  deletingId.value = row.config_id
  try {
    await deleteAssistantConfig(row.config_id)
    toast.success(`已删除智能体「${row.name}」`)
    if (selectedId.value === row.config_id) clearDraft()
    mode.value = 'list'
    await loadAll()
  } catch (e) {
    toast.error(message(e, '删除失败'))
  } finally {
    deletingId.value = null
  }
}

/* 上架 / 下架：发布后的智能体可随时下架，保留发布版本，重新上架即恢复。 */
async function toggleConfigStatus(row: AssistantConfigDto, next: boolean): Promise<void> {
  if (togglingStatusId.value != null) return
  if (!next && !(await ask(
    `下架智能体「${row.name}」？`, '下架后，对话将停止使用该智能体的已发布配置；下架后可删除。你可以随时重新上架。', '下架智能体', true,
  ))) return
  togglingStatusId.value = row.config_id
  try {
    const out = next
      ? await enableAssistantConfig(row.config_id)
      : await disableAssistantConfig(row.config_id)
    const index = configs.value.findIndex((item) => item.config_id === row.config_id)
    if (index >= 0) {
      configs.value[index] = {
        ...configs.value[index],
        status: out.status,
        revision: out.revision,
      }
    }
    toast.success(next ? `已上架「${row.name}」` : `已下架「${row.name}」`)
  } catch (e) {
    toast.error(message(e, `${next ? '上架' : '下架'}失败`))
  } finally {
    togglingStatusId.value = null
  }
}

async function removeSelected(): Promise<void> {
  if (selected.value) await removeConfig(selected.value)
}

function requestSection(key: string): void {
  overviewOpen.value = false
  section.value = key
  if (mainPane.value) mainPane.value.scrollTop = 0
}

async function startCreate(): Promise<void> {
  if (!(await confirmDiscard())) return
  tab.value = 'agents'
  section.value = 'basic'
  overviewOpen.value = false
  loadDraft(null)
  mode.value = 'detail'
}

async function cancelEdit(): Promise<void> {
  if (!(await confirmDiscard())) return
  actionError.value = ''
  if (selected.value) {
    loadDraft(selected.value)
  } else if (configs.value.length) {
    loadDraft(configs.value[0])
  } else {
    loadDraft(null)
  }
}

watch([section, selectedId], () => {
  if (section.value === 'releases' && selectedId.value != null) void loadReleases()
})

onBeforeRouteLeave(async () => Boolean(await confirmDiscard()))

onMounted(async () => {
  schemaLoading.value = true
  await Promise.all([
    loadAll(),
    fetchConversationPolicySchema()
      .then((value) => { schema.value = value })
      .catch(() => { /* 字段目录不可用时保留已有取值，不阻断页面 */ })
      .finally(() => { schemaLoading.value = false }),
  ])
  // 首屏停在卡片目录；不自动选中对象，避免脏检查与「新建/编辑」语义混淆。
  clearDraft()
})

/* ---------- 保存 / 发布 ---------- */
function optionalId(raw: string): number | null {
  const value = Number(raw.trim())
  return Number.isInteger(value) && value > 0 ? value : null
}

async function saveDraft(): Promise<void> {
  actionError.value = ''
  if (draft.templateRef.trim().length > 128) {
    requestSection('basic')
    actionError.value = '模板引用最多 128 个字符'
    return
  }
  if (!draft.name.trim()) {
    section.value = 'basic'
    actionError.value = '名称必填'
    return
  }
  let routes: Record<string, string>
  let tools: Record<string, unknown>
  try {
    if (advancedJson.value) {
      const rawRoutes = parseJson(draft.routesText, 'capability_routes')
      routes = Object.fromEntries(
        Object.entries(rawRoutes).map(([key, value]) => [key, String(value)]),
      )
      tools = parseJson(draft.toolsText, 'tool_enabled')
    } else {
      routes = routesFromVisual()
      tools = toolsFromVisual()
    }
  } catch (e) {
    actionError.value = message(e, 'JSON 解析失败')
    return
  }
  saving.value = true
  try {
    const saved = await saveAssistantConfig({
      name: draft.name.trim(),
      capability_routes: routes,
      knowledge_set_ids: [...draft.ksIds],
      rule_set_id: optionalId(draft.ruleSetId),
      tool_set_id: optionalId(draft.toolSetId),
      tool_enabled: tools,
      prompt_template_ref: draft.templateRef.trim() || null,
      prompt_overrides: promptsAvailable.value ? customPrompts.value : undefined,
      conversation_policy: currentPolicy(),
      config_id: selected.value ? selected.value.config_id : null,
      expected_revision: selected.value ? selected.value.revision : null,
    })
    toast.success(`草稿已保存：#${saved.config_id}（修订 ${saved.revision}）`)
    await loadAll()
    loadDraft(configs.value.find((row) => row.config_id === saved.config_id) ?? saved)
  } catch (e) {
    actionError.value = message(e, '保存失败')
  } finally {
    saving.value = false
  }
}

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
    ok: true,
    detail: routes.length
      ? routes.map(([capability, routeKey]) => `${capability} → ${routeKey}`).join('；')
      : '跟随平台默认路由（按能力自动匹配已启用路由）',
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
  return items
})

const publishBlocked = computed(
  () => publishChecklist.value.some((item) => !item.ok && !item.optional))

function openPublish(): void {
  actionError.value = ''
  if (!selected.value) {
    actionError.value = '请先保存草稿再发布'
    return
  }
  if (dirty.value) {
    actionError.value = '存在未保存修改，请先保存草稿再发布'
    return
  }
  publishTarget.value = selected.value
  publishOpen.value = true
}

async function doPublish(): Promise<void> {
  const row = publishTarget.value
  if (!row) return
  publishing.value = true
  try {
    const out = await publishAssistantConfig(row.config_id)
    toast.success(`已发布 v${out.release.version}，已切换上线版本`)
    publishOpen.value = false
    await loadAll()
    loadDraft(configs.value.find((item) => item.config_id === row.config_id) ?? row)
  } catch (e) {
    actionError.value = message(e, '发布失败')
  } finally {
    publishing.value = false
  }
}

/* ---------- 版本记录 / 回滚 ---------- */
const releases = ref<ReleaseRowDto[]>([])
const releaseError = ref('')
const releaseLoading = ref(false)
const rollingId = ref<number | null>(null)

const releaseColumns: TableColumn[] = [
  { key: 'version', title: '版本', width: '70px', mono: true },
  { key: 'status', title: '状态', width: '110px' },
  { key: 'published_at', title: '发布时间', width: '170px', mono: true },
  { key: 'published_by', title: '发布人', width: '110px' },
  { key: 'actions', title: '操作', width: '140px' },
]

async function loadReleases(): Promise<void> {
  const configId = selectedId.value
  if (configId == null) {
    releases.value = []
    return
  }
  releaseError.value = ''
  releaseLoading.value = true
  try {
    releases.value = await fetchAssistantReleases(configId)
  } catch (e) {
    releaseError.value = message(e, '历史版本加载失败')
  } finally {
    releaseLoading.value = false
  }
}

async function doRollback(row: ReleaseRowDto): Promise<void> {
  if (!selected.value) return
  if (!(await ask(`回滚到 v${row.version}？`, '确认后该版本立即生效，历史版本保留。', '回滚版本'))) return
  rollingId.value = row.release_id
  try {
    const out = await rollbackAssistantConfig(selected.value.config_id, row.release_id)
    toast.success(`已回滚：线上 v${row.version}（原 ${out.rollback.previous_release_id}）`)
    await loadAll()
    await loadReleases()
  } catch (e) {
    releaseError.value = message(e, '回滚失败')
  } finally {
    rollingId.value = null
  }
}

/* ---------- 工具集 ---------- */
const toolOpen = ref(false)
const toolEditing = ref<ToolSetDto | null>(null)
const toolBusy = ref(false)
const toolError = ref('')
const toggling = ref('')
const toolForm = reactive({ name: '', tools: [] as string[] })

const toolColumns: TableColumn[] = [
  { key: 'name', title: '名称' },
  { key: 'tools', title: '工具清单' },
  { key: 'status', title: '状态', width: '110px' },
  { key: 'revision', title: '修订', width: '70px', mono: true },
  { key: 'actions', title: '操作', width: '140px' },
]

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

async function toggleToolSet(row: ToolSetDto, nextStatus?: 'ACTIVE' | 'DISABLED'): Promise<void> {
  const next = nextStatus ?? (row.status === 'ACTIVE' ? 'DISABLED' : 'ACTIVE')
  const key = `tool:${String(row.tool_set_id)}`
  toggling.value = key
  try {
    await updateToolSet(row.tool_set_id, {
      status: next,
      expected_revision: row.revision,
    })
    toast.success(`工具集已${next === 'ACTIVE' ? '启用' : '停用'}`)
    await loadAll()
  } catch (e) {
    error.value = message(e, '启停失败')
  } finally {
    if (toggling.value === key) toggling.value = ''
  }
}
</script>

<template>
  <div class="agent-workspace" :class="{ 'pearl-edit': editing && !error }">
    <header v-if="!editing" class="aw-head">
      <div class="aw-head__title">
        <h2 class="aw-title">智能体配置</h2>
      </div>
      <div class="aw-head__side">
        <span class="aw-online" :title="activeSummary">{{ activeSummary }}</span>
        <BaseButton v-if="tab === 'agents'" type="primary" @click="startCreate">
          新建配置
        </BaseButton>
      </div>
    </header>

    <nav v-if="!editing" class="aw-tabs" role="tablist" aria-label="智能体配置分类">
      <button
        type="button"
        role="tab"
        :aria-selected="tab === 'agents'"
        :class="{ 'is-active': tab === 'agents' }"
        @click="tab = 'agents'"
      >
        智能体配置
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="tab === 'toolsets'"
        :class="{ 'is-active': tab === 'toolsets' }"
        @click="tab = 'toolsets'"
      >
        工具集管理
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="tab === 'global'"
        :class="{ 'is-active': tab === 'global' }"
        @click="tab = 'global'"
      >
        全局配置
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="tab === 'prefs'"
        :class="{ 'is-active': tab === 'prefs' }"
        @click="tab = 'prefs'"
      >
        个人偏好
      </button>
    </nav>

    <ErrorState v-if="error" :text="error" @retry="loadAll" />

    <template v-else-if="tab === 'agents'">
      <!-- 目录：卡片式智能体列表（与知识库页一致的进出方式） -->
      <section v-if="mode === 'list'" class="aw-directory">
        <div class="aw-dirbar">
          <input
            v-model="agentFilter"
            type="search"
            placeholder="搜索名称或状态"
            aria-label="搜索智能体"
          />
          <span class="aw-dirbar__hint">
            共 {{ configs.length }} 个智能体 · 点卡片进入配置
          </span>
        </div>
        <p v-if="loading && !configs.length" class="aw-note" role="status">正在加载智能体…</p>
        <div v-else-if="filteredConfigs.length" class="aw-grid">
          <article
            v-for="item in filteredConfigs"
            :key="item.config_id"
            class="aw-card"
            :class="{ 'is-off': item.status === 'DISABLED' }"
          >
            <button type="button" class="aw-card__main" @click="openConfig(item.config_id)">
              <span class="aw-card__orb" aria-hidden="true" />
              <strong>{{ item.name }}</strong>
              <span class="aw-card__meta">
                <StatusTag
                  v-if="item.status === 'DRAFT'"
                  :tone="tone(item.status)"
                  :text="labelOf(COMMON_STATUS_LABELS, item.status)"
                />
                <em>修订 {{ item.revision }}</em>
              </span>
              <small>知识集 {{ cardKnowledgeCount(item) }} 个 · {{ cardToolName(item) }}</small>
            </button>
            <span v-if="item.status !== 'DRAFT'" class="aw-card__power">
              <BaseSwitch
                size="sm"
                :model-value="item.status === 'PUBLISHED'"
                :loading="togglingStatusId === item.config_id"
                :label="`智能体 ${item.name} 上架状态`"
                @change="(v: boolean) => toggleConfigStatus(item, v)"
              />
              <span>{{ item.status === 'PUBLISHED' ? '已上架' : '已下架' }}</span>
            </span>
            <details class="aw-card__menu">
              <summary :aria-label="`${item.name}的更多操作`"><MoreDots /></summary>
              <div class="aw-card__pop">
                <button
                  type="button"
                  :disabled="deletingId === item.config_id || !canDelete(item)"
                  @click="removeConfig(item)"
                >
                  {{ deletingId === item.config_id ? '删除中…' : '删除智能体' }}
                </button>
                <p v-if="!canDelete(item)">请先下架再删除</p>
              </div>
            </details>
          </article>
        </div>
        <EmptyState
          v-else
          :text="agentFilter ? '没有匹配的智能体' : '还没有智能体，点击右上「新建配置」创建第一个。'"
        />
      </section>

      <template v-else>
      <header class="editor-bar">
        <button type="button" class="aw-back" @click="backToList">
          <AppIcon name="arrowLeft" :size="18" />返回列表
        </button>
        <h2>智能体配置　/　{{ SECTIONS.find(item => item.key === section)?.label }}</h2>
        <span class="aw-status" :class="`is-${statusTone}`" role="status" :title="statusText">{{ statusText }}</span>
        <button class="pearl-theme icon-btn" type="button" :title="isLight ? '切换深色' : '切换浅色'" @click="toggleTheme">
          <AppIcon :name="isLight ? 'moon' : 'sun'" :size="18" />
        </button>
        <BaseButton v-if="canReset" :disabled="!canReset" @click="cancelEdit">取消修改</BaseButton>
        <BaseButton :loading="saving" :disabled="publishing" @click="saveDraft">保存草稿</BaseButton>
        <BaseButton
          type="primary" :loading="publishing"
          :disabled="!canPublish"
          :title="canPublish ? '' : '先保存草稿，且确保没有未保存修改'"
          @click="openPublish"
        >
          发布
        </BaseButton>
      </header>

      <div class="aw-compact">
        <div class="aw-compact__nav" role="tablist" aria-label="配置类别">
          <button
            v-for="item in SECTIONS"
            :key="item.key"
            type="button"
            role="tab"
            :aria-selected="item.key === section"
            :class="{ 'is-active': item.key === section }"
            @click="requestSection(item.key)"
          >
            {{ item.label }}
          </button>
        </div>
      </div>

      <div class="aw-body">
        <AgentSidebar
          :configs="configs"
          :list-visible="false"
          :selected-id="selectedId"
          :section="section"
          :sections="SECTIONS"
          :loading="loading"
          :error="error"
          @select="requestSelect"
          @section="requestSection"
          @retry="loadAll"
        />

        <section ref="mainPane" class="aw-main" aria-live="polite">
          <div v-if="!selected && !isNew" class="aw-panel aw-empty">
            <EmptyState text="暂无智能体配置" />
            <BaseButton type="primary" @click="startCreate">新建配置</BaseButton>
          </div>

          <template v-else>
            <div class="pearl-intro">
              <i class="pearl-orb" aria-hidden="true"></i>
              <div>
                <h1>{{ draft.name.trim() || (isNew ? '新建智能体' : '未命名') }}</h1>
                <p><span :class="{ live: selected?.status === 'PUBLISHED' }">{{ selected ? labelOf(COMMON_STATUS_LABELS, selected.status) : '新草稿' }}</span>　·　{{ draftToolName || '未关联工具集' }}</p>
              </div>
              <button class="aw-overview-toggle" type="button" @click="overviewOpen = true"><AppIcon name="layers" :size="17" />配置概览</button>
            </div>
            <div v-show="section === 'basic'" class="aw-stack">
              <section class="aw-panel">
                <h4>基础信息</h4>
                <BaseInput v-model="draft.name" label="名称" placeholder="运维问答助手" />

                <div class="template-field">
                  <BaseInput v-model="draft.templateRef" label="提示词模板引用（选填）" placeholder="例如 ops_qa:3" :error="draft.templateRef.trim().length > 128 ? '模板引用最多 128 个字符' : ''" />
                  <p class="aw-note">支持模板名、名称:版本或模板 ID。留空使用内置模板。</p>
                </div>
              </section>
              <button class="prompt-link" type="button" @click="requestSection('prompts')">
                <span><strong>提示词</strong><small>设置对话、知识问答和报告的回答风格，以及决策与续步行为</small></span>
                <span>{{ promptsAvailable ? Object.keys(customPrompts).length + ' / 5 自定义' : '未加载' }}　→</span>
              </button>
              <section v-if="selected && !isNew && (selected.status !== 'DRAFT' || canDelete(selected))" class="aw-panel lifecycle">
                <h4>智能体管理</h4>
                <span v-if="selected && selected.status !== 'DRAFT'" class="aw-power">
                  <BaseSwitch
                    size="sm"
                    :model-value="selected.status === 'PUBLISHED'"
                    :loading="togglingStatusId === selected.config_id"
                    :label="`智能体 ${selected.name} 上架状态`"
                    @change="(v: boolean) => selected && toggleConfigStatus(selected, v)"
                  />
                  <span>{{ selected.status === 'PUBLISHED' ? '已上架' : '已下架' }}</span>
                </span>
                <BaseButton
                  v-if="selected && !isNew && canDelete(selected)"
                  type="danger"
                  :loading="deletingId === selected.config_id"
                  @click="removeSelected"
                >
                  {{ deletingId === selected.config_id ? '删除中…' : '删除智能体' }}
                </BaseButton>
              </section>
            </div>

            <div v-show="section === 'prompts'" class="aw-stack">
              <PromptSection v-if="promptsAvailable" :key="selectedId ?? 'new'" v-model="draft.promptOverrides" />
              <p v-else class="aw-panel">当前接口未返回提示词，请更新并重启后端后刷新。保存其他设置会保留原提示词。</p>
            </div>

            <div v-show="section === 'routes'" class="aw-stack">
              <section class="aw-panel">
                <header class="aw-panel__head">
                  <div>
                    <h4>能力路由</h4>
                    <p class="aw-note">
                      留空表示跟随平台默认路由（按能力自动匹配已启用路由）；只有具名路由才需要显式绑定。
                    </p>
                  </div>
                  <BaseButton @click="toggleAdvanced">
                    {{ advancedJson ? '切换可视化' : '高级 JSON' }}
                  </BaseButton>
                </header>
                <template v-if="!advancedJson">
                  <div v-for="(row, index) in routeRows" :key="index" class="aw-route">
                    <select v-model="row.capability" aria-label="能力">
                      <option v-for="cap in routeCapabilities" :key="cap" :value="cap">
                        {{ cap }}
                      </option>
                    </select>
                    <select v-model="row.routeKey" aria-label="模型路由">
                      <option value="">未选择路由</option>
                      <option
                        v-for="route in routesFor(row.capability)"
                        :key="String(route.routeId)"
                        :value="String(route.routeKey)"
                      >
                        {{ route.routeKey }} · {{ route.modelName ?? '—' }}{{ route.enabled ? '' : '（停用）' }}
                      </option>
                    </select>
                    <BaseButton @click="routeRows.splice(index, 1)">移除</BaseButton>
                  </div>
                  <p v-if="!routeRows.length" class="aw-note">
                    当前跟随平台默认路由；如需指定具名路由，可添加一条后选择。
                  </p>
                  <BaseButton @click="addRoute">添加能力路由</BaseButton>
                </template>
                <textarea
                  v-else
                  v-model="draft.routesText"
                  rows="5"
                  class="aw-area mono"
                  aria-label="capability_routes JSON"
                />
              </section>
            </div>

            <div v-show="section === 'policy'" class="aw-stack">
              <PolicySection
                v-model="draft.policy"
                :schema="schema"
                :loading="schemaLoading"
              />
            </div>

            <div v-show="section === 'rules'" class="aw-stack">
              <section class="aw-panel">
                <h4>规则集</h4>
                <label class="aw-field">
                  <span>引用规则集</span>
                  <select v-model="draft.ruleSetId">
                    <option value="">（不引用）</option>
                    <option
                      v-for="rs in ruleSets"
                      :key="rs.rule_set_id"
                      :value="String(rs.rule_set_id)"
                    >
                      {{ rs.name }} · {{ rs.version_count }} 个版本
                    </option>
                    <option
                      v-if="draft.ruleSetId && !ruleSets.some((r) => String(r.rule_set_id) === draft.ruleSetId)"
                      :value="draft.ruleSetId"
                    >
                      #{{ draft.ruleSetId }}（已不存在，请重新选择）
                    </option>
                  </select>
                  <small>规则集来自「规则构建」；留空表示不引用。</small>
                </label>
              </section>
            </div>

            <div v-show="section === 'tools'" class="aw-stack">
              <section class="aw-panel">
                <h4>工具集</h4>
                <label class="aw-field">
                  <span>引用工具集</span>
                  <select v-model="draft.toolSetId" @change="onToolSetChange">
                    <option value="">（不引用）</option>
                    <option
                      v-for="t in activeToolSets"
                      :key="t.tool_set_id"
                      :value="String(t.tool_set_id)"
                    >
                      {{ t.name }} · {{ t.tools.length }} 个工具
                    </option>
                  </select>
                  <small>仅列出启用状态的工具集；绑定不等于修改全局工具集。</small>
                </label>

                <div class="aw-subhead">
                  <span>工具开关</span>
                  <span class="aw-note">按工具集自动列出，保存为布尔映射</span>
                </div>
                <textarea
                  v-if="advancedJson"
                  v-model="draft.toolsText"
                  rows="5"
                  class="aw-area mono"
                  aria-label="tool_enabled JSON"
                />
                <template v-else>
                  <div v-if="toolToggles.length" class="aw-toggles">
                    <label v-for="tool in toolToggles" :key="tool.name" class="aw-toggle">
                      <BaseSwitch
                        size="sm"
                        :model-value="tool.enabled"
                        :label="`工具 ${toolLabel(tool.name)} 启用状态`"
                        @change="(v: boolean) => (tool.enabled = v)"
                      />
                      <span :title="tool.name">{{ toolLabel(tool.name) }}</span>
                    </label>
                  </div>
                  <p v-else class="aw-note">当前未选择工具集；可从下方追加工具。</p>
                  <div class="aw-addrow">
                    <select v-model="extraTool" aria-label="追加工具">
                      <option value="">选择要追加的工具…</option>
                      <option v-for="item in extraToolOptions" :key="item.code" :value="item.code">
                        {{ item.label }}（{{ item.code }}）
                      </option>
                    </select>
                    <BaseButton :disabled="!extraTool" @click="addTool">添加工具</BaseButton>
                  </div>
                </template>
              </section>
            </div>

            <div v-show="section === 'knowledge'" class="aw-stack">
              <section class="aw-panel">
                <h4>知识集</h4>
                <BaseCheckList
                  v-model="draft.ksIds"
                  :options="ksOptions"
                  :loading="loading"
                  empty-text="还没有知识库，请先到「知识库配置」创建并上传文档"
                  search-placeholder="搜索知识库名称或分类"
                />
                <p class="aw-note">改动后需重新发布才生效。</p>
              </section>
            </div>

            <div v-show="section === 'releases'" class="aw-stack">
              <section class="aw-panel">
                <header class="aw-panel__head">
                  <div>
                    <h4>发布历史</h4>
                    <p class="aw-note">回滚只切换活动指针，历史快照不改写。</p>
                  </div>
                  <BaseButton :disabled="!selected" :loading="releaseLoading" @click="loadReleases">
                    刷新
                  </BaseButton>
                </header>
                <p v-if="isNew || !selected" class="aw-note">保存草稿后才能查看该配置的发布记录。</p>
                <ErrorState
                  v-else-if="releaseError"
                  :text="releaseError"
                  @retry="loadReleases"
                />
                <BaseTable
                  v-else
                  :columns="releaseColumns"
                  :rows="releases"
                  row-key="release_id"
                  :loading="releaseLoading"
                >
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
                    <span v-else class="aw-note">当前线上</span>
                  </template>
                  <template #empty>
                    <EmptyState text="该配置尚未发布过" />
                  </template>
                </BaseTable>
              </section>
            </div>
          </template>
        </section>

        
      </div>

      </template>
    </template>

    <section v-else-if="tab === 'toolsets'" class="aw-tabbody">
      <header class="aw-tabhead">
        <div>
          <h3>工具集管理</h3>
          <p class="aw-note">工具集是全局资源；智能体在「工具集」类别中引用它。</p>
        </div>
        <BaseButton type="primary" @click="openToolCreate">新建工具集</BaseButton>
      </header>
      <section class="aw-panel">
        <BaseTable :columns="toolColumns" :rows="toolSets" row-key="tool_set_id">
          <template #cell-tools="{ value }">
            <span class="tool-names">
              {{ ((value as string[] | undefined) ?? []).map((c) => toolLabel(c)).join('、') || '—' }}
            </span>
          </template>
          <template #cell-status="{ row }">
            <span class="toggle-cell" :class="{ 'is-off': (row as ToolSetDto).status !== 'ACTIVE' }">
              <BaseSwitch
                size="sm"
                :model-value="(row as ToolSetDto).status === 'ACTIVE'"
                :loading="toggling === `tool:${String((row as ToolSetDto).tool_set_id)}`"
                :label="`工具集 ${String((row as ToolSetDto).name ?? '')} 启用状态`"
                @change="(v: boolean) => toggleToolSet(row as ToolSetDto, v ? 'ACTIVE' : 'DISABLED')"
              />
              <span>{{ (row as ToolSetDto).status === 'ACTIVE' ? '启用' : '停用' }}</span>
            </span>
          </template>
          <template #cell-actions="{ row }">
            <BaseButton @click="openToolEdit(row as ToolSetDto)">编辑</BaseButton>
          </template>
          <template #empty>
            <EmptyState text="尚未配置工具集" />
          </template>
        </BaseTable>
      </section>
    </section>

    <section v-else-if="tab === 'global'" class="aw-tabbody">
      <header class="aw-tabhead">
        <div>
          <h3>全局配置</h3>
          <p class="aw-note">全局生效，保存后立即生效，无需发布；关闭后所有数据源拒绝智能体自主查询</p>
        </div>
      </header>
      <FreeQueryPolicyPanel />
    </section>

    <section v-else class="aw-tabbody">
      <header class="aw-tabhead">
        <div>
          <h3>个人偏好</h3>
          <p class="aw-note">只对当前登录用户生效，由后端按用户隔离。</p>
        </div>
      </header>
      <UserPreferencePanel />
    </section>

    <!-- 窄屏概览抽屉 -->
    <BaseDrawer v-model:open="overviewOpen" title="配置概览" :width="360">
      <OverviewPanel @section="requestSection"
        :status="selected?.status ?? (isNew ? 'DRAFT' : '')"
        :revision="selected?.revision ?? null"
        :knowledge-count="draft.ksIds.length"
        :rule-name="draftRuleName"
        :tool-name="draftToolName"
        :online="activeSummary"
        :dirty="dirty"
      />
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
            <p class="aw-note">{{ item.detail }}</p>
          </div>
        </div>
      </div>
      <p v-if="publishBlocked" class="aw-err">存在阻断项，请先修正。</p>
      <template #footer>
        <BaseButton @click="publishOpen = false">取消</BaseButton>
        <BaseButton
          type="primary"
          :disabled="publishBlocked"
          :loading="publishing"
          @click="doPublish"
        >
          确认发布
        </BaseButton>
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
          <span class="aw-note">勾选后智能体才能调用。</span>
        </div>
        <p v-if="toolError" class="aw-err" role="alert">{{ toolError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="toolOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="toolBusy" @click="saveToolSet">保存</BaseButton>
      </template>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.agent-workspace {
  --aw-bg: #131519;
  --aw-nav: #1c2026;
  --aw-surface: #22262d;
  --aw-panel: #252a32;
  --aw-input: #191d23;
  --aw-border: #363d48;
  --aw-border-subtle: #2d333d;
  --aw-primary: #4878d8;
  --aw-primary-hover: #5a89e5;
  --aw-selected: #26354d;
  --aw-focus: #91b6ff;
  --aw-text: #e7ebf2;
  --aw-muted: #a3adbc;
  --aw-success: #76b9a1;
  --aw-warning: #e3bd78;
  --aw-danger: #ed9296;
  --aw-radius: 12px;
  --aw-control-radius: 7px;
  --aw-gap: 16px;
  --aw-padding: 20px;
  --aw-font: 14px;
  --aw-control-height: 38px;
  --aw-motion: 180ms;

  position: relative;
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: 100%;
  min-height: 0;
  box-sizing: border-box;
  padding: 20px 24px 14px;
  overflow: hidden;
  color: var(--aw-text);
  font-size: var(--aw-font);
  background: radial-gradient(ellipse at 45% 0%, #20242c 0%, var(--aw-bg) 58%);
  container-type: inline-size;
}

/* ---------- 页头 / 一级 Tab ---------- */
.aw-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 12px 24px;
  flex-wrap: wrap;
  flex: none;
}
.aw-crumb {
  margin: 0 0 4px;
  color: var(--aw-muted);
  font-size: 11px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}
.aw-title {
  margin: 0;
  font-size: 24px;
  line-height: 32px;
  font-weight: 700;
  letter-spacing: -0.02em;
}
.aw-head__side {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}
.aw-online {
  max-width: 380px;
  overflow: hidden;
  color: var(--aw-muted);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.aw-tabs {
  display: flex;
  flex: none;
  gap: 2px;
  border-bottom: 1px solid var(--aw-border-subtle);
}
.aw-tabs button {
  position: relative;
  height: 44px;
  padding: 0 14px;
  border: 0;
  background: none;
  color: var(--aw-muted);
  font: 13.5px var(--font-ui);
  cursor: pointer;
  transition: color 140ms var(--ease, ease);
}
.aw-tabs button::after {
  position: absolute;
  right: 12px;
  bottom: -1px;
  left: 12px;
  height: 2px;
  border-radius: 2px;
  background: transparent;
  content: '';
  transition: background 160ms var(--ease, ease);
}
.aw-tabs button:hover { color: var(--aw-text); }
.aw-tabs button.is-active { color: var(--aw-text); }
.aw-tabs button.is-active::after { background: var(--aw-primary); }

/* ---------- 智能体目录：卡片网格（与知识库页一致） ---------- */
.aw-directory {
  display: flex;
  flex-direction: column;
  gap: 14px;
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding-bottom: 16px;
  scrollbar-width: thin;
}
.aw-dirbar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  flex: none;
}
.aw-dirbar input {
  width: min(280px, 100%);
  height: var(--aw-control-height);
  padding: 0 12px;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-control-radius);
  background: var(--aw-input);
  color: var(--aw-text);
  font: 13px var(--font-ui);
}
.aw-dirbar input:focus-visible { border-color: var(--aw-focus); outline: none; }
.aw-dirbar__hint { color: var(--aw-muted); font-size: 12px; }
.aw-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(240px, 100%), 1fr));
  gap: 14px;
  align-content: start;
}
.aw-card {
  position: relative;
  display: flex;
  min-width: 0;
}
.aw-card__main {
  display: grid;
  gap: 8px;
  width: 100%;
  height: 100%;
  padding: 18px 18px 14px;
  border: 1px solid var(--aw-border-subtle);
  border-radius: var(--aw-radius);
  background: var(--aw-surface);
  color: var(--aw-muted);
  font: 13px var(--font-ui);
  text-align: left;
  cursor: pointer;
  transition: border-color 150ms var(--ease, ease), background 150ms var(--ease, ease);
}
.aw-card__main:hover,
.aw-card__main:focus-visible {
  border-color: var(--aw-primary);
  background: var(--aw-panel);
  outline: none;
}
.aw-card__orb {
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: radial-gradient(circle at 32% 28%, #dfe4f0 0%, #91a8cc 34%, #2b3240 78%);
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.18);
}
.aw-card__main strong {
  overflow: hidden;
  padding-right: 76px;
  color: var(--aw-text);
  font-size: 15px;
  font-weight: 640;
  letter-spacing: -0.01em;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.aw-card__meta { display: flex; align-items: center; gap: 8px; }
.aw-card__meta em {
  color: var(--aw-muted);
  font-style: normal;
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
}
.aw-card__main small {
  padding-right: 26px;
  color: var(--aw-muted);
  font-size: 11.5px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.aw-card__power {
  position: absolute;
  top: 14px;
  right: 14px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--aw-muted);
  font-size: 11px;
  white-space: nowrap;
}
.aw-card.is-off .aw-card__main { opacity: 0.62; }
.aw-card.is-off .aw-card__main:hover,
.aw-card.is-off .aw-card__main:focus-visible { opacity: 0.88; }
.aw-card.is-off .aw-card__orb { filter: grayscale(1); opacity: 0.7; }
.aw-card__menu { position: absolute; right: 10px; bottom: 10px; }
.aw-card__menu summary {
  padding: 4px 8px;
  border-radius: 6px;
  color: var(--aw-muted);
  font-size: 14px;
  line-height: 1;
  list-style: none;
  cursor: pointer;
}
.aw-card__menu summary::-webkit-details-marker { display: none; }
.aw-card__menu summary:hover,
.aw-card__menu[open] summary {
  background: rgba(255, 255, 255, 0.06);
  color: var(--aw-text);
}
.aw-card__pop {
  position: absolute;
  right: 0;
  top: calc(100% + 6px);
  z-index: 5;
  width: max-content;
  min-width: 132px;
  padding: 6px;
  border: 1px solid var(--aw-border);
  border-radius: 9px;
  background: var(--aw-panel);
  box-shadow: 0 12px 28px rgba(0, 0, 0, 0.4);
}
.aw-card__pop button {
  width: 100%;
  padding: 8px 10px;
  border: 0;
  border-radius: 6px;
  background: none;
  color: var(--aw-danger);
  font: 12.5px var(--font-ui);
  text-align: left;
  cursor: pointer;
}
.aw-card__pop button:hover:not(:disabled) { background: rgba(237, 146, 150, 0.12); }
.aw-card__pop button:disabled { color: var(--aw-muted); cursor: not-allowed; }
.aw-card__pop p { margin: 4px 6px 2px; color: var(--aw-muted); font-size: 11px; }

/* ---------- 详情返回条 ---------- */
.aw-back {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  flex: none;
  white-space: nowrap;
  cursor: pointer;
}

/* ---------- 三栏 ---------- */
.aw-body {
  display: grid;
  grid-template-columns: 184px minmax(0, 1fr) 252px;
  gap: var(--aw-gap);
  flex: 1 1 auto;
  min-height: 0;
  min-width: 0;
}
.aw-main,
.aw-overview,
.aw-sidebar {
  min-width: 0;
  min-height: 0;
}
.aw-main {
  display: flex;
  flex-direction: column;
  gap: 14px;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 4px;
  scrollbar-width: thin;
  container-type: inline-size;
}
.aw-overview {
  overflow-y: auto;
  scrollbar-width: thin;
}
.aw-power {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--aw-muted);
  font-size: 12px;
  white-space: nowrap;
}
.aw-overview-toggle {
  display: none;
  flex: none;
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-control-radius);
  background: var(--aw-input);
  color: var(--aw-text);
  font: 12px var(--font-ui);
  cursor: pointer;
}
.aw-stack {
  display: flex;
  flex-direction: column;
  gap: var(--aw-gap);
  padding-bottom: 8px;
}
.aw-panel {
  min-width: 0;
  padding: var(--aw-padding);
  border: 1px solid var(--aw-border-subtle);
  border-radius: var(--aw-radius);
  background: var(--aw-surface);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.035);
}
.aw-panel h4 {
  margin: 0 0 12px;
  font-size: 14px;
  font-weight: 640;
}
.aw-panel__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}
.aw-panel__head h4 { margin-bottom: 2px; }
.aw-note {
  margin: 0;
  color: var(--aw-muted);
  font-size: 11.5px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.aw-err {
  margin: 6px 0 0;
  color: var(--aw-danger);
  font-size: 12px;
}
.aw-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 48px 20px;
}

/* ---------- 表单控件（沿用页面现有控件，仅统一尺寸与配色） ---------- */
.aw-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}
.aw-field > span {
  color: var(--aw-muted);
  font-size: 12px;
}
.aw-field small {
  color: var(--aw-muted);
  font-size: 11px;
  line-height: 1.5;
}
.aw-field select,
.aw-route select,
.aw-addrow select,
.aw-area,
.aw-compact select {
  width: 100%;
  height: var(--aw-control-height);
  padding: 0 10px;
  border: 1px solid var(--aw-border);
  border-radius: var(--aw-control-radius);
  background: var(--aw-input);
  color: var(--aw-text);
  font: 13px var(--font-ui);
}
.aw-field select:focus-visible,
.aw-route select:focus-visible,
.aw-addrow select:focus-visible,
.aw-area:focus-visible,
.aw-compact select:focus-visible {
  outline: 2px solid var(--aw-focus);
  outline-offset: 1px;
}
.aw-area {
  height: auto;
  padding: 8px 10px;
  line-height: 1.5;
  resize: vertical;
}
.aw-route {
  display: grid;
  grid-template-columns: 130px minmax(0, 1fr) auto;
  gap: 8px;
  align-items: center;
  margin-bottom: 8px;
}
.aw-subhead {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin: 16px 0 8px;
  padding-top: 14px;
  border-top: 1px solid var(--aw-border-subtle);
  color: var(--aw-text);
  font-size: 13px;
}
.aw-toggles {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 4px 14px;
}
.aw-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  padding: 5px 0;
  font-size: 12.5px;
}
.aw-toggle > span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.aw-addrow {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
}
.aw-addrow select { flex: 1 1 auto; min-width: 0; }

/* ---------- 底部操作栏 ---------- */
.editor-bar, .lifecycle, .prompt-link {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.editor-bar { flex: none; padding-bottom: 14px; border-bottom: 1px solid var(--aw-border-subtle); }
.editor-bar h2 { font-size: 19px; margin: 0; max-width: 35%; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.editor-bar .aw-status { flex: 1 1 120px; }
.template-field { margin-top: 18px; }
.template-field p { margin-top: 6px; }
.lifecycle h4 { margin: 0 auto 0 0; }
.prompt-link {
  justify-content: space-between;
  padding: 18px 20px;
  text-align: left;
  color: var(--aw-text);
  background: var(--aw-surface);
  border: 1px solid var(--aw-border-subtle);
  border-radius: var(--aw-radius);
  cursor: pointer;
  font: inherit;
}
.prompt-link:hover { border-color: var(--aw-focus); }
.prompt-link small { display: block; color: var(--aw-muted); margin-top: 6px; font-size: 13px; }
.prompt-link span:last-child { color: var(--aw-focus); font-size: 13px; }
.aw-status {
  margin-right: auto;
  min-width: 0;
  overflow: hidden;
  color: var(--aw-muted);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.aw-status.is-ok { color: var(--aw-success); }
.aw-status.is-warn { color: var(--aw-warning); }
.aw-status.is-danger { color: var(--aw-danger); }
.aw-status.is-busy { color: var(--aw-focus); }

/* ---------- 工具集 / 偏好一级视图 ---------- */
.aw-tabbody {
  display: flex;
  flex-direction: column;
  gap: 14px;
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding-bottom: 20px;
}
.aw-tabhead {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}
.aw-tabhead h3 {
  margin: 0 0 3px;
  font-size: 16px;
  font-weight: 640;
}
.tool-names { font-size: 12.5px; }
.toggle-cell {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
}
.toggle-cell.is-off { color: var(--aw-muted); }

/* ---------- 抽屉内沿用 ---------- */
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
  color: var(--txt-3);
  font-size: 11px;
  letter-spacing: 0.04em;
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
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.02);
}
.check-row.is-block { border-color: rgba(229, 88, 88, 0.5); }
.check-row.is-warn { border-color: rgba(230, 180, 80, 0.5); }
.check-body {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.check-body strong { font-size: 12.5px; }
.mono { font-family: var(--font-mono); font-size: 12px; }

/* 单栏切换器：默认隐藏，由下面的容器查询打开（基础规则必须在前，避免覆盖） */
.aw-compact {
  display: none;
  flex-direction: column;
  gap: 8px;
  flex: none;
}
.aw-compact__field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  color: var(--aw-muted);
  font-size: 11.5px;
}
.aw-compact__nav {
  display: flex;
  gap: 4px;
  overflow-x: auto;
  padding-bottom: 2px;
  scrollbar-width: thin;
}
.aw-compact__nav button {
  flex: none;
  height: 32px;
  padding: 0 12px;
  border: 1px solid var(--aw-border-subtle);
  border-radius: 999px;
  background: var(--aw-input);
  color: var(--aw-muted);
  font: 12.5px var(--font-ui);
  cursor: pointer;
}
.aw-compact__nav button.is-active {
  border-color: var(--aw-primary);
  background: var(--aw-selected);
  color: var(--aw-text);
}

/* ---------- 窄屏：两栏（隐藏右栏，抽屉可访问） ---------- */
@container (max-width: 1279px) {
  .aw-body { grid-template-columns: 176px minmax(0, 1fr); }
  .aw-overview { display: none; }
  .aw-overview-toggle { display: inline-flex; align-items: center; }
}
/* ---------- 单栏：对象选择器 + 横向类别导航 ---------- */
@container (max-width: 899px) {
  .aw-body { grid-template-columns: minmax(0, 1fr); }
  .aw-sidebar { display: none; }
  .aw-compact { display: flex; }
}
@container (max-width: 559px) {
  .aw-panel { padding: 16px; }
  .aw-route { grid-template-columns: 104px minmax(0, 1fr); }
  .aw-route > :last-child { grid-column: 1 / -1; justify-self: start; }
  .aw-toggles { grid-template-columns: minmax(0, 1fr); }
  .editor-bar .aw-status { flex-basis: 100%; }
  .editor-bar { gap: 6px; }
  .aw-online { display: none; }
  .aw-title { font-size: 20px; line-height: 28px; }
  .aw-addrow { flex-wrap: wrap; }
  .aw-addrow select { flex-basis: 100%; }
}

@media (max-width: 1024px) {
  .agent-workspace { padding: 14px 16px 0; }
}
@media (max-width: 559px) {
  .agent-workspace { padding: 12px 12px 0; }
}
@media (prefers-reduced-motion: reduce) {
  .agent-workspace *,
  .agent-workspace *::before,
  .agent-workspace *::after {
    animation-duration: 0.01ms !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}
</style>
