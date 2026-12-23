<script setup lang="ts">
import { renderMarkdown } from '@/utils/markdown'
import MoreDots from '@/components/ui/MoreDots.vue'
/* M3-04 知识库工作台：文档管道状态 / 上传与重试 / 三类失效之一的下架 /
 * 知识库 / 文档 / 知识加工。
 * 后端：core/api/v1/knowledge.py + core/modules/knowledge/service.py */
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { ApiClientError, snakeToCamel } from '@/api/client'
import { useToastStore } from '@/stores/toast'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseSwitch from '@/components/ui/BaseSwitch.vue'
import MoreActions, { type MoreAction } from '@/components/ui/MoreActions.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import { useAuthStore } from '@/stores/auth'
import AppIcon from '@/components/icons/AppIcon.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import {
  DOC_STATUS_LABELS,
  DOC_TYPE_LABELS,
  KNOWLEDGE_STATUS_LABELS,
  labelOf,
} from '@/utils/labels'
import {
  addKnowledgeSetMember,
  createKnowledgeCategory,
  createKnowledgeSet,
  deleteKnowledgeCategory,
  deleteKnowledgeSet,
  deprecateKnowledgeDocument,
  downloadKnowledgeAttachment,
  fetchChunkOptions,
  fetchCleanStrategies,
  fetchDocumentCleanConfig,
  fetchDocumentCleanResult,
  fetchDocumentChunkConfig,
  fetchDocumentChunkGroups,
  fetchKnowledgeCategories,
  fetchKnowledgeDocuments,
  fetchKnowledgeSetMembers,
  fetchKnowledgeSetPolicyFields,
  fetchKnowledgeSets,
  removeKnowledgeSetMember,
  republishKnowledgeDocument,
  reprocessKnowledgeDocument,
  searchKnowledge,
  fetchVectorIndexStatus,
  upgradeVectorIndex,
  updateDocumentChunkConfig,
  updateKnowledgeCategory,
  updateKnowledgeChunk,
  updateKnowledgeSet,
  uploadKnowledgeDocument,
  previewKnowledgeUpload,
} from '@/api/endpoints'
import type { DocumentCleanConfigDto } from '@/api/endpoints'
import type {
  ChunkConfigDetailDto,
  ChunkConfigDto,
  ChunkOptionsDto,
  CleanResultDto,
  CleanStrategyDto,
  KnowledgeCategoryDto,
  KnowledgeChunkDto,
  KnowledgeChunkGroupDto,
  KnowledgeDocumentRowDto,
  KnowledgeSearchResultDto,
  KnowledgeSetDto,
  KnowledgeSetMemberDto,
  KnowledgeSetPolicyFieldDto,
  VectorIndexStatusDto,
} from '@/api/types'
import {
  buildCleanView,
  humanizeCleanWarning,
  modeAdjustmentWarning,
  normalizeCleanStrategyLibrary,
} from '@/utils/knowledgePipeline'

import { useActionConfirm } from '@/composables/useActionConfirm'

const ask = useActionConfirm()
const auth = useAuthStore()
const canManage = computed(() => auth.me?.permissionCodes.includes('knowledge:manage'))

const toast = useToastStore()

const docs = ref<KnowledgeDocumentRowDto[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 10
const loading = ref(false)
const error = ref('')
const statusFilter = ref('')
const actingId = ref<number | null>(null)

const directorySets = ref<KnowledgeSetDto[]>([])
const sets = computed(() => directorySets.value.filter(s => s.status !== 'DISABLED'))
const activeKsId = ref<number | null>(null)

/* 目录筛选与右侧工具面板：宽屏默认展开，1366 等窄桌面默认收起（面板改为覆盖式抽屉）。 */
const ksFilter = ref('')
const overview = ref(true)
const toolOpen = ref(false)
const directoryError = ref('')
const directoryBusy = ref(false)
const activeSet = computed(() => directorySets.value.find(s => Number(s.ksId) === activeKsId.value))
const filteredSets = computed(() => {
  const q = ksFilter.value.trim().toLowerCase()
  if (!q) return directorySets.value
  return directorySets.value.filter(
    (s) => s.name.toLowerCase().includes(q) || (s.category ?? '').toLowerCase().includes(q),
  )
})


function message(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

function fmt(value: string | null): string {
  return value ? value.replace('T', ' ').slice(0, 19) : '—'
}

function tone(status: string): 'ok' | 'warning' | 'neutral' | 'critical' {
  if (status === 'PUBLISHED' || status === 'ACTIVE') return 'ok'
  if (status === 'FAILED' || status === 'MANUAL_REVIEW') return 'critical'
  if (status === 'DEPRECATED' || status === 'DISABLED') return 'neutral'
  return 'warning'
}

/* 列表只保留一列“状态”：管道阶段直接可读（索引中…），发布后即显示“启用”。 */
const PIPELINE_STATE_LABELS: Record<string, string> = {
  UPLOADED: '已上传',
  PARSING: '解析中',
  CHUNKING: '分段中',
  INDEXING: '索引中',
  PUBLISHED: '启用',
  FAILED: '失败',
  MANUAL_REVIEW: '待人工复核',
  DEPRECATED: '已下架',
  INDEX_STALE: '索引过期',
}

function docStateText(row: KnowledgeDocumentRowDto): string {
  if (row.docStatus !== 'ACTIVE') return '已停用'
  return PIPELINE_STATE_LABELS[row.versionStatus] ?? row.versionStatus
}

function docStateTone(row: KnowledgeDocumentRowDto): 'ok' | 'warning' | 'neutral' | 'critical' {
  if (row.docStatus !== 'ACTIVE') return 'neutral'
  return tone(row.versionStatus)
}

async function fetchDocs(): Promise<void> {
  const res = await fetchKnowledgeDocuments({
    page: page.value,
    pageSize,
    status: statusFilter.value || undefined,
    knowledgeSetId: activeKsId.value ?? undefined,
  })
  docs.value = res.items
  total.value = res.total
}

async function loadDocs(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    await fetchDocs()
  } catch (e) {
    error.value = message(e, '知识文档加载失败')
  } finally {
    loading.value = false
  }
}

/* 管道运行中（解析/分段/索引）每 2 秒静默刷新，发布/失败后自动停；
 * 让“索引中 → 启用”无需手动刷新。 */
const PIPELINE_RUNNING = ['UPLOADED', 'PARSING', 'CHUNKING', 'INDEXING']
const REFRESH_INTERVAL_MS = 2000
let pollTimer: number | undefined
const pipelineRunning = computed(
  () => docs.value.some((d) => PIPELINE_RUNNING.includes(d.versionStatus)),
)

function stopPoll(): void {
  if (pollTimer !== undefined) {
    window.clearInterval(pollTimer)
    pollTimer = undefined
  }
}

function startPoll(): void {
  if (pollTimer !== undefined) return
  pollTimer = window.setInterval(async () => {
    try {
      await fetchDocs()
    } catch {
      /* 轮询失败保留上次结果，下一拍再试 */
    }
    if (!pipelineRunning.value) stopPoll()
  }, REFRESH_INTERVAL_MS)
}

watch(pipelineRunning, (running) => (running ? startPoll() : stopPoll()))
onUnmounted(stopPoll)

async function loadSets(): Promise<void> {
  directoryBusy.value = true
  directoryError.value = ''
  try {
    directorySets.value = await fetchKnowledgeSets({ includeDisabled: true })
    if (activeKsId.value && !directorySets.value.some((s) => Number(s.ksId) === activeKsId.value)) {
      activeKsId.value = null
    }
    searchKsIds.value = searchKsIds.value.filter(id => sets.value.some(s => s.ksId === id))
    if (!searchKsIds.value.length && activeKsId.value === null) searchKsIds.value = sets.value.map((s) => s.ksId)
  } catch (e) {
    directoryError.value = message(e, '知识库加载失败')
  } finally {
    directoryBusy.value = false
  }
}

/* ---------- 分类字典（M4-64）：分类只能从字典里选，不允许随手输入 ---------- */
const categories = ref<KnowledgeCategoryDto[]>([])
const categoryBusy = ref(false)
const categoryError = ref('')
const categoryOpen = ref(false)          // 「分类管理」抽屉
const newCategoryName = ref('')
const newCategoryBusy = ref(false)
const categoryNames = reactive<Record<number, string>>({})

async function loadCategories(): Promise<void> {
  categoryBusy.value = true
  categoryError.value = ''
  try {
    categories.value = await fetchKnowledgeCategories()
    for (const c of categories.value) {
      if (!(c.categoryId in categoryNames)) categoryNames[c.categoryId] = c.name
    }
  } catch (e) {
    categoryError.value = message(e, '分类加载失败')
  } finally {
    categoryBusy.value = false
  }
}

function openCategoryManager(): void {
  categoryOpen.value = true
  newCategoryName.value = ''
  void loadCategories()
}

async function addCategory(): Promise<void> {
  const name = newCategoryName.value.trim()
  if (!name) {
    categoryError.value = '请填写分类名称'
    return
  }
  newCategoryBusy.value = true
  categoryError.value = ''
  try {
    const created = await createKnowledgeCategory({ name })
    newCategoryName.value = ''
    await loadCategories()
    toast.success(`分类「${created.name}」已创建`)
  } catch (e) {
    categoryError.value = categoryReason(e)
  } finally {
    newCategoryBusy.value = false
  }
}

async function renameCategory(c: KnowledgeCategoryDto): Promise<void> {
  const name = (categoryNames[c.categoryId] ?? '').trim()
  if (!name || name === c.name) return
  categoryError.value = ''
  try {
    await updateKnowledgeCategory(c.categoryId, { name })
    await loadCategories()
    await loadSets()
    toast.success(`分类已改名为「${name}」`)
  } catch (e) {
    categoryError.value = categoryReason(e)
    categoryNames[c.categoryId] = c.name
  }
}

async function toggleCategory(c: KnowledgeCategoryDto): Promise<void> {
  categoryError.value = ''
  try {
    await updateKnowledgeCategory(c.categoryId, {
      status: c.status === 'ACTIVE' ? 'DISABLED' : 'ACTIVE',
    })
    await loadCategories()
  } catch (e) {
    categoryError.value = categoryReason(e)
  }
}

async function removeCategory(c: KnowledgeCategoryDto): Promise<void> {
  if (!(await ask(`删除分类「${c.name}」？`, '仍有知识库使用该分类时会被拒绝。', '删除分类', true))) return
  categoryError.value = ''
  try {
    await deleteKnowledgeCategory(c.categoryId)
    await loadCategories()
    toast.success(`分类「${c.name}」已删除`)
  } catch (e) {
    categoryError.value = categoryReason(e)
  }
}

function categoryReason(e: unknown): string {
  if (e instanceof ApiClientError) {
    if (e.details?.reason === 'name_exists') return '分类名称已存在，请换一个名称'
    if (e.details?.reason === 'in_use') return '该分类仍被知识库使用，请先把这些知识库改到其他分类'
  }
  return message(e, '分类操作失败')
}

/* ---------- 知识库目录（knowledge_set：分类/分级 + 检索策略 + 成员挂载） ----------
 * 知识集已并入本页：一个知识库 = 一类资料目录，检索策略按库生效，成员是该库挂载的文档版本；
 * 授权按整库在「角色与权限」勾选。 */
type KsTab = 'basic' | 'policy' | 'members'
const ksOpen = ref(false)
const ksTab = ref<KsTab>('basic')
const ksEditing = ref<KnowledgeSetDto | null>(null)
const ksSaving = ref(false)
const ksError = ref('')
const ksForm = reactive({
  name: '',
  categoryId: null as number | null,
  status: 'ACTIVE' as 'ACTIVE' | 'DISABLED',
})

/* 检索策略字段目录由后端下发（service.RETRIEVER_POLICY_FIELDS），前端只做展示与校验提示。 */
const KS_POLICY_LABELS: Record<string, string> = {
  vector_top_k: '向量召回条数',
  keyword_top_k: '关键词召回条数',
  rrf_k: 'RRF 融合参数 k',
  rerank_enabled: '启用重排',
  rerank_top_n: '重排保留条数',
  min_score: '最低相关度',
  parent_expand: '父段扩展上下文',
  budget_tokens: '上下文预算 tokens',
  exact_enabled: '精确匹配通道',
  ef: '向量检索 ef',
}
const KS_POLICY_GROUPS: { title: string; hint: string; keys: string[] }[] = [
  {
    title: '召回通道',
    hint: '向量/关键词各取前 K 条，再按 RRF 融合；精确匹配用于编号类查询',
    keys: ['vector_top_k', 'keyword_top_k', 'rrf_k', 'exact_enabled'],
  },
  {
    title: '重排与阈值',
    hint: '开启重排后对候选再排序；最低相关度过低的片段会被丢弃',
    keys: ['rerank_enabled', 'rerank_top_n', 'min_score'],
  },
  {
    title: '上下文与索引',
    hint: '父块扩展补全上下文；预算 tokens 控制送入模型的上限',
    keys: ['parent_expand', 'budget_tokens', 'ef'],
  },
]
const ksPolicyFields = ref<KnowledgeSetPolicyFieldDto[]>([])
const ksPolicy = reactive<Record<string, number | boolean>>({})

const ksPolicyFieldMap = computed(() => {
  const map = new Map<string, KnowledgeSetPolicyFieldDto>()
  for (const f of ksPolicyFields.value) map.set(f.key, f)
  return map
})
const ksPolicyGroups = computed(() =>
  KS_POLICY_GROUPS.map((g) => ({
    ...g,
    fields: g.keys.map((k) => ksPolicyFieldMap.value.get(k)).filter(Boolean) as KnowledgeSetPolicyFieldDto[],
  })).filter((g) => g.fields.length > 0),
)

async function ensureKsPolicyFields(): Promise<void> {
  if (ksPolicyFields.value.length) return
  try {
    ksPolicyFields.value = await fetchKnowledgeSetPolicyFields()
  } catch {
    ksPolicyFields.value = []
  }
}

/** 策略配置回读：响应体已 camelCase，既要认 snake 键也要认 camel 键，避免把非默认值当默认覆盖。 */
function policyRawValue(cfg: Record<string, unknown> | undefined, key: string): unknown {
  if (!cfg) return undefined
  if (cfg[key] !== undefined) return cfg[key]
  return cfg[snakeToCamel(key)]
}

function initKsPolicy(base?: Record<string, unknown>): void {
  for (const key of Object.keys(ksPolicy)) delete ksPolicy[key]
  for (const f of ksPolicyFields.value) {
    const raw = policyRawValue(base, f.key)
    if (f.type === 'bool') ksPolicy[f.key] = typeof raw === 'boolean' ? raw : Boolean(f.default)
    else ksPolicy[f.key] = typeof raw === 'number' ? raw : Number(f.default)
  }
}

function setKsPolicyNumber(key: string, event: Event): void {
  const raw = Number((event.target as HTMLInputElement).value)
  ksPolicy[key] = Number.isFinite(raw) ? raw : 0
}

function setKsPolicyBool(key: string, event: Event): void {
  ksPolicy[key] = (event.target as HTMLInputElement).checked
}

function selectKs(id: number | null): void {
  overview.value = false
  toolOpen.value = false
  searchResult.value = null
  searchError.value = ''
  searchKsIds.value = sets.value.filter(s => id === null || Number(s.ksId) === id).map(s => s.ksId)
  activeKsId.value = id
  page.value = 1
  if (id) uploadKs.value = String(id)
  void loadDocs()
}

async function openKsCreate(): Promise<void> {
  ksEditing.value = null
  ksTab.value = 'basic'
  Object.assign(ksForm, { name: '', categoryId: null, status: 'ACTIVE' })
  ksError.value = ''
  await Promise.all([ensureKsPolicyFields(), loadCategories()])
  initKsPolicy()
  ksOpen.value = true
}

async function openKsEdit(s: KnowledgeSetDto): Promise<void> {
  ksEditing.value = s
  ksTab.value = 'basic'
  Object.assign(ksForm, {
    name: s.name,
    categoryId: s.categoryId ?? null,
    status: s.status === 'DISABLED' ? 'DISABLED' : 'ACTIVE',
  })
  ksError.value = ''
  await Promise.all([ensureKsPolicyFields(), loadCategories()])
  initKsPolicy(s.retrieverConfig)
  ksOpen.value = true
}

async function openKsMembers(s: KnowledgeSetDto): Promise<void> {
  await openKsEdit(s)
  await switchKsTab('members')
}

async function switchKsTab(tab: KsTab): Promise<void> {
  ksTab.value = tab
  if (tab === 'members' && ksEditing.value) await loadMembers()
}

async function saveKs(): Promise<void> {
  ksError.value = ''
  const name = ksForm.name.trim()
  if (!name) {
    ksError.value = '请填写知识库名称'
    return
  }
  ksSaving.value = true
  try {
    if (ksEditing.value) {
      await updateKnowledgeSet(ksEditing.value.ksId, {
        name,
        categoryId: ksForm.categoryId,
        retrieverConfig: { ...ksPolicy },
        status: ksForm.status,
        expectedRevision: ksEditing.value.revision,
      })
      toast.success(`知识库「${name}」已更新`)
    } else {
      const created = await createKnowledgeSet({
        name,
        categoryId: ksForm.categoryId,
        retrieverConfig: { ...ksPolicy },
      })
      toast.success(`知识库「${created.name}」已创建。请在「角色与权限」中分配访问范围，已有全部授权的角色自动包含此库。`)
      overview.value = false
      toolOpen.value = false
      searchKsIds.value = [created.ksId]
      activeKsId.value = created.ksId
      uploadKs.value = String(created.ksId)
    }
    ksOpen.value = false
    await loadSets()
    await loadDocs()
  } catch (e) {
    if (e instanceof ApiClientError && e.details?.reason === 'referenced_by_assistant') {
      ksError.value = '该知识库仍被智能体引用。请先在「智能体发布」中解除绑定并更新发布。'
      await loadSets()
      if (ksEditing.value && activeSet.value) ksEditing.value.assistantRefCount = activeSet.value.assistantRefCount
      ksForm.status = 'ACTIVE'
    } else if (e instanceof ApiClientError && e.code === 'COMMON-1409') {
      await loadSets()
      ksError.value = '配置已被更新，请关闭并重新打开设置，核对最新内容后再保存。'
    } else {
      ksError.value = message(e, '保存失败')
    }
  } finally {
    ksSaving.value = false
  }
}

/* ---------- 成员文档：挂载 / 移除（只改归属，不动文档与向量） ---------- */
const members = ref<KnowledgeSetMemberDto[]>([])
const memberDocs = ref<KnowledgeDocumentRowDto[]>([])
const memberLoading = ref(false)
const memberError = ref('')
const pickedVersion = ref('')
const addingMember = ref(false)

const memberColumns: TableColumn[] = [
  { key: 'title', title: '文档' },
  { key: 'docType', title: '类型', width: '80px' },
  { key: 'version', title: '版本', width: '64px', mono: true },
  { key: 'versionStatus', title: '版本状态', width: '110px' },
  { key: 'publishedAt', title: '发布时间', width: '160px', mono: true },
  { key: 'actions', title: '操作', width: '90px' },
]

const availableDocs = computed(() => {
  const used = new Set(members.value.map((m) => m.documentVersionId))
  return memberDocs.value.filter((d) => !used.has(d.docVersionId))
})

async function loadMembers(): Promise<void> {
  if (!ksEditing.value) return
  memberLoading.value = true
  memberError.value = ''
  try {
    const [rows, pageRes] = await Promise.all([
      fetchKnowledgeSetMembers(Number(ksEditing.value.ksId)),
      fetchKnowledgeDocuments({ page: 1, pageSize: 200 }),
    ])
    members.value = rows
    memberDocs.value = pageRes.items
  } catch (e) {
    memberError.value = message(e, '成员文档加载失败')
  } finally {
    memberLoading.value = false
  }
}

async function addMember(): Promise<void> {
  if (!ksEditing.value || !pickedVersion.value) return
  addingMember.value = true
  memberError.value = ''
  try {
    await addKnowledgeSetMember(Number(ksEditing.value.ksId), Number(pickedVersion.value))
    toast.success('文档已挂载到该知识库')
    pickedVersion.value = ''
    await loadMembers()
    await loadSets()
    await loadDocs()
  } catch (e) {
    memberError.value = message(e, '挂载失败')
  } finally {
    addingMember.value = false
  }
}

async function removeMember(row: KnowledgeSetMemberDto): Promise<void> {
  if (!ksEditing.value) return
  if (!(await ask(`从知识库移除「${row.title}」？`, '仅解除归属，不下架文档、不删向量。', '移除文档', true))) return
  memberError.value = ''
  try {
    await removeKnowledgeSetMember(Number(ksEditing.value.ksId), row.documentVersionId)
    toast.success('已从知识库移除（文档与向量不变）')
    await loadMembers()
    await loadSets()
    await loadDocs()
  } catch (e) {
    memberError.value = message(e, '移除失败')
  }
}

function ksNames(ids?: number[]): string {
  if (!ids || !ids.length) return '—'
  return ids.map((id) => ksName(Number(id))).join('、')
}

/* ---------- 知识库删除 ---------- */
function ksDeleteReason(e: unknown): string {
  if (e instanceof ApiClientError) {
    const d = e.details ?? {}
    const reason = String(d.reason ?? '')
    if (reason === 'has_active_members') {
      return `知识库内还有 ${String(d.active_members ?? '多')} 篇已启用文档，请先下架文档或把它们移出知识库后再删除`
    }
    if (reason === 'referenced_by_assistant') {
      return '该知识库已被智能体配置引用，请先到「智能体配置」取消勾选后再删除'
    }
    return e.message || '删除失败'
  }
  return message(e, '删除失败')
}

async function removeKs(s: KnowledgeSetDto): Promise<void> {
  const name = s.name
  if (!(await ask(`删除知识库「${name}」？`, '知识库内仍有已启用文档、被智能体或同步源引用时会被拒绝。', '删除知识库', true))) {
    return
  }
  try {
    await deleteKnowledgeSet(Number(s.ksId))
    toast.success(`知识库「${name}」已删除`)
    if (activeKsId.value === Number(s.ksId)) activeKsId.value = null
    if (uploadKs.value === String(s.ksId)) uploadKs.value = ''
    searchKsIds.value = searchKsIds.value.filter((id) => id !== Number(s.ksId))
    await loadSets()
    await loadDocs()
  } catch (e) {
    toast.error(ksDeleteReason(e))
  }
}

async function loadAll(): Promise<void> {
  await Promise.all([loadDocs(), loadSets()])
}
onMounted(loadAll)

const columns: TableColumn[] = [
  { key: 'title', title: '标题' },
  { key: 'docType', title: '类型', width: '80px' },
  { key: 'ksIds', title: '知识库', width: '180px' },
  { key: 'versionStatus', title: '状态', width: '110px' },
  { key: 'publishedAt', title: '发布时间', width: '170px', mono: true },
  { key: 'actions', title: '操作', width: '170px' },
]

function documentActions(row: KnowledgeDocumentRowDto): MoreAction[] {
  const busy = actingId.value === row.docVersionId
  return [
    { label: '下载原件', disabled: downloadingId.value === row.docVersionId,
      onClick: () => downloadAttachment(row.docVersionId, row.title) },
    { label: retryLabel(row), hidden: !canRetry(row), disabled: busy, onClick: () => reprocess(row) },
    { label: '重新上架', hidden: row.versionStatus !== 'DEPRECATED', disabled: busy, onClick: () => republish(row) },
    { label: '下架', hidden: row.docStatus !== 'ACTIVE', disabled: busy, danger: true,
      onClick: () => deprecate(row) },
  ]
}

const sourceColumns: TableColumn[] = [
  { key: 'name', title: '名称' },
  { key: 'baseUrl', title: '地址' },
  { key: 'spaceKey', title: '空间', width: '110px' },
  { key: 'knowledgeSetIds', title: '同步到知识库', width: '180px' },
  { key: 'status', title: '状态', width: '100px' },
  { key: 'cursor', title: '水位', width: '170px', mono: true },
  { key: 'lastSyncAt', title: '最近同步', width: '170px', mono: true },
  { key: 'lastError', title: '最近错误', width: '220px' },
  { key: 'actions', title: '操作', width: '260px' },
]

/* ---------- 上传（三步：分段模式 → 文件 → 确认） ---------- */
const uploadOpen = ref(false)
const uploadStep = ref(1)
const uploadFile = ref<File | null>(null)
const uploadTitle = ref('')
const uploadKs = ref('')
const uploadBusy = ref(false)
const uploadError = ref('')

const chunkOptions = ref<ChunkOptionsDto | null>(null)
const chunkForm = reactive<ChunkConfigDto>({
  mode: 'PARENT_CHILD',
  separatorPreset: 'PARAGRAPH',
  separator: '\n\n',
  chunkSize: 128,
  overlap: 0,
  parentSize: 512,
})
const customSeparator = ref('')

/* 清洗策略 */
const cleanStrategy = ref('STANDARD')
const cleanStrategyId = ref<number | null>(null)
const cleanLibrary = ref<CleanStrategyDto[]>([])
const customCleanRules = ref<{ pattern: string; replacement: string }[]>([])
const excludePatterns = ref('')  /* 逗号分隔的排除行正则 */
const cleanStrategies = ref<{ value: string; label: string; desc: string }[]>([])

function loadCleanOptions(): void {
  const clean = (chunkOptions.value as any)?.clean
  if (clean?.strategies) cleanStrategies.value = clean.strategies
  if (clean?.default) cleanStrategy.value = clean.default
}

async function loadCleanLibrary(): Promise<void> {
  try {
    cleanLibrary.value = await fetchCleanStrategies()
  } catch {
    /* 策略库加载失败时仍可用内置清洗口径，不阻断上传 */
  }
}

const usableCleanLibrary = computed(() =>
  cleanLibrary.value.filter((s) => s.status === 'ACTIVE'),
)

const cleanSummary = computed(() => {
  if (cleanStrategy.value === 'STRATEGY') {
    const picked = cleanLibrary.value.find(
      (s) => s.cleanStrategyId === cleanStrategyId.value,
    )
    if (!picked) return '策略库策略（未选择）'
    return `策略库：${picked.name}${picked.stepSummary ? `（${picked.stepSummary}）` : ''}`
  }
  const s = cleanStrategies.value.find((x) => x.value === cleanStrategy.value)
  return s?.label ?? '标准清洗（推荐）'
})
const selectedUploadCleanDisabled = computed(() => {
  if (cleanStrategy.value !== 'STRATEGY' || !cleanStrategyId.value) return false
  const picked = cleanLibrary.value.find((s) => s.cleanStrategyId === cleanStrategyId.value)
  return Boolean(picked && picked.status !== 'ACTIVE')
})

async function loadChunkOptions(): Promise<void> {
  if (chunkOptions.value) return
  try {
    chunkOptions.value = await fetchChunkOptions()
    applyDefaults(chunkOptions.value.defaults)
    loadCleanOptions()
  } catch {
    /* 选项接口失败时保留本地默认值，不阻断上传 */
  }
}

function applyDefaults(cfg: ChunkConfigDto): void {
  Object.assign(chunkForm, cfg)
  const preset = chunkOptions.value?.separatorPresets.find(
    (p) => p.value === cfg.separatorPreset,
  )
  if (cfg.separatorPreset === 'CUSTOM') customSeparator.value = cfg.separator
  else if (preset) chunkForm.separator = preset.separator
}

function onSeparatorChange(): void {
  const preset = chunkOptions.value?.separatorPresets.find(
    (p) => p.value === chunkForm.separatorPreset,
  )
  if (chunkForm.separatorPreset === 'CUSTOM') {
    chunkForm.separator = customSeparator.value || '\n\n'
  } else if (preset) {
    chunkForm.separator = preset.separator
  }
}

function onCustomSeparator(): void {
  if (chunkForm.separatorPreset !== 'CUSTOM') return
  chunkForm.separator = customSeparator.value || '\n\n'
}

const modeLabel = computed(
  () => chunkOptions.value?.modes.find((m) => m.value === chunkForm.mode)?.label ?? '父子分段',
)
const separatorLabel = computed(
  () =>
    chunkOptions.value?.separatorPresets.find((p) => p.value === chunkForm.separatorPreset)
      ?.label ?? '按段落（空行）',
)
const chunkSummary = computed(() => {
  const base = `${modeLabel.value} · ${separatorLabel.value} · 每段 ≤ ${chunkForm.chunkSize} 字`
  return chunkForm.overlap > 0 ? `${base} · 重叠 ${chunkForm.overlap} 字` : base
})

function openUpload(): void {
  uploadOpen.value = true
  uploadStep.value = 1
  uploadFile.value = null
  uploadTitle.value = ''
  uploadKs.value = activeSet.value?.status === 'DISABLED' ? '' : activeKsId.value
    ? String(activeKsId.value)
    : (sets.value[0] ? String(sets.value[0].ksId) : '')
  uploadError.value = ''
  void loadChunkOptions()
  void loadCleanLibrary()
}

function nextUploadStep(): void {
  uploadError.value = ''
  if (uploadStep.value === 2) {
    if (chunkForm.chunkSize < 32 || chunkForm.chunkSize > 4096) {
      uploadError.value = '每段字数需在 32 ~ 4096 之间'
      return
    }
    if (chunkForm.overlap < 0 || chunkForm.overlap > Math.floor(chunkForm.chunkSize / 2)) {
      uploadError.value = `重叠字数不能超过每段字数的一半（≤ ${Math.floor(chunkForm.chunkSize / 2)}）`
      return
    }
    if (cleanStrategy.value === 'STRATEGY') {
      if (!cleanStrategyId.value) {
        uploadError.value = '请选择一个自定义清洗策略，或切换回内置清洗口径'
        return
      }
      const picked = cleanLibrary.value.find((s) => s.cleanStrategyId === cleanStrategyId.value)
      if (!picked || picked.status !== 'ACTIVE') {
        uploadError.value = '所选清洗策略已停用或不可用，请重新选择启用策略，或切换回内置清洗口径'
        return
      }
    }
    onCustomSeparator()
  }
  if (uploadStep.value === 1 && !uploadFile.value) {
    uploadError.value = '请选择文件'
    return
  }
  uploadStep.value = Math.min(3, uploadStep.value + 1)
}

function prevUploadStep(): void {
  uploadError.value = ''
  uploadStep.value = Math.max(1, uploadStep.value - 1)
}

const uploadCleanConfig = computed(() => (cleanStrategy.value === 'STRATEGY'
        ? { strategy: 'STRATEGY', strategyId: cleanStrategyId.value }
        : {
            strategy: cleanStrategy.value,
            customRules: customCleanRules.value.filter((r) => r.pattern),
            excludePatterns: excludePatterns.value.split(/[,，]+/).map((s) => s.trim()).filter(Boolean),
          }))
const previewResult = ref<Awaited<ReturnType<typeof previewKnowledgeUpload>> | null>(null)
const previewBusy = ref(false)
const previewError = ref('')
let previewVersion = 0
watch([uploadFile, chunkForm, uploadCleanConfig, uploadOpen], () => {
  previewVersion++
  previewResult.value = null
  previewError.value = ''
  previewBusy.value = false
}, { deep: true })
async function previewChunks() {
  if (!uploadFile.value || previewBusy.value) return
  const version = ++previewVersion
  previewBusy.value = true
  previewError.value = ''
  try {
    const result = await previewKnowledgeUpload(uploadFile.value, chunkForm, uploadCleanConfig.value)
    if (version === previewVersion) previewResult.value = result
  } catch (e) {
    if (version === previewVersion) previewError.value = message(e, '分段预览失败')
  } finally {
    if (version === previewVersion) previewBusy.value = false
  }
}

function pickFile(event: Event): void {
  const input = event.target as HTMLInputElement
  uploadFile.value = input.files && input.files.length ? input.files[0] : null
}

function parseIds(raw: string): number[] {
  return raw
    .split(/[,，\s]+/)
    .map((v) => Number(v.trim()))
    .filter((v) => Number.isInteger(v) && v > 0)
}

/** 上传向导：勾选/取消挂载知识集（内部仍以逗号串提交） */
function toggleUploadKs(ksId: number): void {
  const ids = parseIds(uploadKs.value)
  const next = ids.includes(ksId) ? ids.filter((i) => i !== ksId) : [...ids, ksId]
  uploadKs.value = next.join(',')
}

function ksName(id: number): string {
  return sets.value.find((s) => Number(s.ksId) === id)?.name ?? `#${id}`
}

async function doUpload(): Promise<void> {
  uploadError.value = ''
  if (!uploadFile.value) {
    uploadError.value = '请选择文件'
    uploadStep.value = 2
    return
  }
  uploadBusy.value = true
  try {
    const out = await uploadKnowledgeDocument(uploadFile.value, {
      title: uploadTitle.value.trim() || undefined,
      knowledgeSetIds: parseIds(uploadKs.value),
      chunkConfig: { ...chunkForm, separator: chunkForm.separator || '\n\n' },
      cleanConfig: uploadCleanConfig.value,
    })
    toast.success(`已上传：版本 #${out.docVersionId}，${chunkSummary.value}，清洗策略：${cleanSummary.value}；后台正在解析与索引`)
    uploadOpen.value = false
    await loadDocs()
  } catch (e) {
    uploadError.value = message(e, '上传失败')
  } finally {
    uploadBusy.value = false
  }
}

/* ---------- 清洗结果回看（M4-47：看清“清洗成什么样”） ---------- */
const cleanResultOpen = ref(false)
const cleanResultTarget = ref<KnowledgeDocumentRowDto | null>(null)
const cleanResult = ref<CleanResultDto | null>(null)
const cleanDetail = ref<DocumentCleanConfigDto | null>(null)
const cleanResultBusy = ref(false)
const cleanResultError = ref('')
const cleanSectionIndex = ref(-1)

const cleanFullText = computed(() =>
  (cleanResult.value?.sections ?? []).map((s) => s.text).join('\n\n'),
)
const cleanShownText = computed(() => {
  const result = cleanResult.value
  if (!result) return ''
  const idx = cleanSectionIndex.value
  return idx >= 0 && idx < result.sections.length ? result.sections[idx].text : cleanFullText.value
})
const cleanReductionPct = computed(() => {
  const result = cleanResult.value
  if (!result || !result.rawChars || result.rawChars <= 0) return null
  if (result.cleanChars >= result.rawChars) return null
  return Math.round((1 - result.cleanChars / result.rawChars) * 100)
})
const CLEAN_STRATEGY_LABELS: Record<string, string> = {
  NONE: '不清洗',
  BASIC: '基础清洗',
  STANDARD: '标准清洗（推荐）',
  CUSTOM: '自定义规则',
  STRATEGY: '自定义策略库',
}

const cleanStrategyText = computed(() => {
  const result = cleanResult.value
  if (!result) return ''
  if (result.strategy === 'STRATEGY') {
    const hit = cleanLibrary.value.find((s) => s.cleanStrategyId === result.strategyId)
    const name = hit?.name ?? (result as { strategyName?: string | null }).strategyName ?? ''
    const summary = result.stepSummary || hit?.stepSummary || ''
    if (name || summary) {
      return `策略库：${name || '未记录名称'}${summary ? `（${summary}）` : ''}`
    }
    return CLEAN_STRATEGY_LABELS.STRATEGY
  }
  if (result.stepSummary) return result.stepSummary
  const hit = cleanStrategies.value.find((s) => s.value === result.strategy)
  return hit?.label ?? CLEAN_STRATEGY_LABELS[result.strategy] ?? result.strategy ?? '—'
})

/** 文档详情/清洗回看：按版本实际 clean_config 展示（含策略库名称/步骤摘要与回退告警）。 */
const cleanResultView = computed(() => {
  const result = cleanResult.value
  if (!result) return null
  const detail = cleanDetail.value
  const cfgRaw = detail?.cleanConfig
  const cfg = cfgRaw
    ? { ...cfgRaw, stepSummary: cfgRaw.stepSummary || detail?.stepSummary || result.stepSummary || '' }
    : { strategy: result.strategy, strategyId: result.strategyId, stepSummary: result.stepSummary }
  const binding =
    detail?.cleanConfigBinding ??
    detail?.clean_config_binding ??
    result.cleanConfigBinding ??
    result.clean_config_binding ??
    null
  const warnings = Array.from(
    new Set([
      ...(result.warnings ?? []),
      ...((detail?.warnings as string[] | undefined) ?? []),
    ]),
  )
  return buildCleanView(
    {
      cleanConfig: cfg,
      cleanConfigBinding: binding,
      warnings,
    },
    normalizeCleanStrategyLibrary(cleanLibrary.value),
  )
})

const cleanResultWarnings = computed(() => {
  const list = (cleanResult.value?.warnings ?? []).map((w) => humanizeCleanWarning(String(w)))
  const fallback = cleanResultView.value?.fallbackWarning?.trim() ?? ''
  return fallback ? list.filter((w) => w.trim() !== fallback) : list
})

const chunkAdjustmentText = computed(() => modeAdjustmentWarning(chunkDetail.value))

const CHUNK_MODE_NAMES: Record<string, string> = {
  GENERAL: '通用分段',
  PARENT_CHILD: '父子分段',
  HEADING: '按标题分段',
  SEMANTIC: '按语义分段',
  QA: '按问答分段',
}

function chunkModeLabel(mode: unknown): string {
  const key = String(mode ?? '').toUpperCase()
  return CHUNK_MODE_NAMES[key] ?? (key || '—')
}

async function openCleanResult(row: KnowledgeDocumentRowDto): Promise<void> {
  cleanResultTarget.value = row
  cleanResultOpen.value = true
  cleanResult.value = null
  cleanDetail.value = null
  cleanResultError.value = ''
  cleanSectionIndex.value = -1
  cleanResultBusy.value = true
  if (!cleanLibrary.value.length) void loadCleanLibrary()
  try {
    const [res, detail] = await Promise.allSettled([
      fetchDocumentCleanResult(row.docVersionId),
      fetchDocumentCleanConfig(row.docVersionId),
    ])
    if (res.status === 'fulfilled') {
      cleanResult.value = res.value
      if (detail.status === 'fulfilled') cleanDetail.value = detail.value
    } else {
      throw res.reason
    }
  } catch (e) {
    cleanResultError.value = message(e, '读取清洗结果失败')
  } finally {
    cleanResultBusy.value = false
  }
}

function retryCleanResult(): void {
  if (cleanResultTarget.value) void openCleanResult(cleanResultTarget.value)
}

async function copyCleanText(): Promise<void> {
  if (!cleanShownText.value) return
  try {
    await navigator.clipboard.writeText(cleanShownText.value)
    toast.success('已复制到剪贴板')
  } catch {
    toast.error('当前环境不允许访问剪贴板，请手动选择文本复制')
  }
}

/* ---------- 分段配置查看 / 重切 ---------- */
const chunkOpen = ref(false)
const chunkTarget = ref<KnowledgeDocumentRowDto | null>(null)
const chunkDetail = ref<ChunkConfigDetailDto | null>(null)
const chunkBusy = ref(false)
const chunkError = ref('')
const EDITABLE_STATUSES = ['FAILED', 'MANUAL_REVIEW', 'INDEX_STALE']
const chunkEditable = computed(
  () => !!chunkDetail.value && EDITABLE_STATUSES.includes(chunkDetail.value.status),
)

/* 分段明细（父段→子段树形）：查看 + 搜索 + 手动修改 */
const chunkGroups = ref<KnowledgeChunkGroupDto[]>([])
const collapsedChunkIds = ref<Set<number>>(new Set())
const chunkTotal = ref(0)
const chunkPage = ref(1)
const chunkPageSize = 10
const chunkKeyword = ref('')
const chunkListBusy = ref(false)
const chunkListError = ref('')
const editingChunkId = ref<number | null>(null)
const editingContent = ref('')
const savingChunk = ref(false)
const chunkTotalPages = computed(() =>
  Math.max(1, Math.ceil(chunkTotal.value / chunkPageSize)),
)

const VECTOR_STATE_LABELS: Record<string, string> = {
  DONE: '已向量化',
  PENDING: '待向量化',
  FAILED: '向量化失败',
  STALE: '待更新',
  PURGED: '已清理',
}

function vectorStateLabel(state: string | null): string {
  if (!state) return '—'
  return VECTOR_STATE_LABELS[state] ?? state
}

function toggleChunkGroup(chunkId: number): void {
  const next = new Set(collapsedChunkIds.value)
  if (next.has(chunkId)) next.delete(chunkId)
  else next.add(chunkId)
  collapsedChunkIds.value = next
}

function isChunkCollapsed(chunkId: number): boolean {
  return collapsedChunkIds.value.has(chunkId)
}

async function loadChunks(resetPage = false): Promise<void> {
  if (!chunkTarget.value) return
  if (resetPage) chunkPage.value = 1
  chunkListError.value = ''
  chunkListBusy.value = true
  try {
    const out = await fetchDocumentChunkGroups(chunkTarget.value.docVersionId, {
      page: chunkPage.value,
      pageSize: chunkPageSize,
      keyword: chunkKeyword.value,
    })
    chunkGroups.value = out.groups
    chunkTotal.value = out.total
    collapsedChunkIds.value = new Set()
  } catch (e) {
    chunkListError.value = message(e, '读取分段明细失败')
  } finally {
    chunkListBusy.value = false
  }
}

function goChunkPage(p: number): void {
  if (p < 1 || p > chunkTotalPages.value || p === chunkPage.value) return
  chunkPage.value = p
  void loadChunks()
}

function startEditChunk(c: KnowledgeChunkDto): void {
  editingChunkId.value = c.chunkId
  editingContent.value = c.content
  chunkListError.value = ''
}

function cancelEditChunk(): void {
  editingChunkId.value = null
  editingContent.value = ''
}

async function saveChunkEdit(): Promise<void> {
  if (editingChunkId.value == null) return
  const text = editingContent.value.trim()
  if (!text) {
    chunkListError.value = '分段正文不能为空'
    return
  }
  chunkListError.value = ''
  savingChunk.value = true
  try {
    await updateKnowledgeChunk(editingChunkId.value, text)
    toast.success('分段已更新，正在重新向量化，检索将使用新内容')
    cancelEditChunk()
    await loadChunks()
    await loadChunkDetail()
  } catch (e) {
    chunkListError.value = message(e, '保存分段失败')
  } finally {
    savingChunk.value = false
  }
}

async function loadChunkDetail(): Promise<void> {
  if (!chunkTarget.value) return
  chunkDetail.value = await fetchDocumentChunkConfig(chunkTarget.value.docVersionId)
}

async function openChunkConfig(row: KnowledgeDocumentRowDto): Promise<void> {
  chunkOpen.value = true
  chunkTarget.value = row
  chunkDetail.value = null
  chunkError.value = ''
  chunkGroups.value = []
  chunkTotal.value = 0
  chunkPage.value = 1
  chunkKeyword.value = ''
  cancelEditChunk()
  chunkBusy.value = true
  try {
    await loadChunkOptions()
    const detail = await fetchDocumentChunkConfig(row.docVersionId)
    chunkDetail.value = detail
    applyDefaults(detail.chunkConfig)
    void loadChunks()
  } catch (e) {
    chunkError.value = message(e, '读取分段配置失败')
  } finally {
    chunkBusy.value = false
  }
}

async function saveChunkConfig(): Promise<void> {
  if (!chunkTarget.value) return
  chunkError.value = ''
  uploadError.value = ''
  if (chunkForm.chunkSize < 32 || chunkForm.chunkSize > 4096) {
    chunkError.value = '每段字数需在 32 ~ 4096 之间'
    return
  }
  if (chunkForm.overlap > Math.floor(chunkForm.chunkSize / 2)) {
    chunkError.value = `重叠字数不能超过每段字数的一半（≤ ${Math.floor(chunkForm.chunkSize / 2)}）`
    return
  }
  onCustomSeparator()
  chunkBusy.value = true
  try {
    await updateDocumentChunkConfig(chunkTarget.value.docVersionId, {
      ...chunkForm,
      separator: chunkForm.separator || '\n\n',
    })
    toast.success(`已更新「${chunkTarget.value.title}」的分段配置，正在重新切分`)
    chunkOpen.value = false
    await loadDocs()
  } catch (e) {
    chunkError.value = message(e, '保存分段配置失败')
  } finally {
    chunkBusy.value = false
  }
}

/* ---------- 文档操作 ---------- */
async function reprocess(row: KnowledgeDocumentRowDto): Promise<void> {
  actingId.value = row.docVersionId
  try {
    await reprocessKnowledgeDocument(row.docId)
    toast.success('已重新入队，状态会自动更新')
    await loadDocs()
  } catch (e) {
    error.value = message(e, '重试失败')
  } finally {
    actingId.value = null
  }
}

async function deprecate(row: KnowledgeDocumentRowDto): Promise<void> {
  if (!(await ask(`下架「${row.title}」？`, '下架后立即不可检索（向量异步清理）。', '下架文档', true))) return
  actingId.value = row.docVersionId
  try {
    await deprecateKnowledgeDocument(row.docId)
    toast.success('已下架：版本 DEPRECATED，向量待异步清理')
    await loadDocs()
  } catch (e) {
    error.value = message(e, '下架失败')
  } finally {
    actingId.value = null
  }
}

async function republish(row: KnowledgeDocumentRowDto): Promise<void> {
  if (!(await ask(`重新上架「${row.title}」？`, '将复用原件重新解析、索引，完成后自动变为启用。', '重新上架'))) return
  actingId.value = row.docVersionId
  try {
    await republishKnowledgeDocument(row.docId)
    toast.success('已重新入队，索引完成后自动启用')
    await loadDocs()
  } catch (e) {
    toast.error(ksDeleteReason(e))
  } finally {
    actingId.value = null
  }
}

function canRetry(row: KnowledgeDocumentRowDto): boolean {
  return ['FAILED', 'MANUAL_REVIEW', 'INDEXING', 'INDEX_STALE', 'PUBLISHED'].includes(row.versionStatus)
}

function retryLabel(row: KnowledgeDocumentRowDto): string {
  return row.versionStatus === 'PUBLISHED' || row.versionStatus === 'INDEX_STALE'
    ? '重建索引' : '重试'
}

/* ---------- 检索测试 / 附件下载 ---------- */
const searchQuery = ref('')
const searchTopK = ref('8')
const manualWeight = ref(false)
const keywordPercent = ref(50)
const scoreByChunk = computed(() => new Map(searchResult.value?.items.map(item => [item.chunkId, item])))
const searchKsIds = ref<number[]>([])
const searchBusy = ref(false)
const searchError = ref('')
const searchResult = ref<KnowledgeSearchResultDto | null>(null)
const downloadingId = ref<number | null>(null)

/* ---------- 索引诊断（M4-58 BM25） ---------- */
const indexStatus = ref<VectorIndexStatusDto | null>(null)
const indexBusy = ref(false)

const KEYWORD_SOURCE_LABELS: Record<string, string> = {
  bm25: 'BM25',
  bm25_empty: 'BM25 无命中',
  chunk_term_fallback: '词表兜底',
  chunk_term: '词表近似',
  legacy_collection: '旧集合降级',
  bm25_error: 'BM25 不可用',
  none: '',
}

const keywordSourceLabel = computed(() => {
  const debug = searchResult.value?.debug as Record<string, unknown> | undefined
  const src = typeof debug?.keyword_source === 'string' ? debug.keyword_source : ''
  return KEYWORD_SOURCE_LABELS[src] ?? ''
})

/** 重排状态（M4-61）：model=已生效，degraded=服务不可用但检索仍可用，disabled=未开启 */
const rerankLabel = computed(() => {
  const debug = searchResult.value?.debug as Record<string, unknown> | undefined
  const info = debug?.rerank as Record<string, unknown> | undefined
  if (!info) return ''
  const src = typeof info.source === 'string' ? info.source : ''
  const model = typeof info.model === 'string' && info.model ? info.model : ''
  if (src === 'model') return model ? `重排 ${model}` : '重排已生效'
  if (src === 'degraded') return '重排降级（保持融合排序）'
  if (src === 'unavailable') return '重排未就绪（保持融合排序）'
  return ''
})

async function loadIndexStatus(): Promise<void> {
  indexBusy.value = true
  try {
    indexStatus.value = await fetchVectorIndexStatus()
  } catch (e) {
    toast.error(message(e, '读取索引状态失败'))
  } finally {
    indexBusy.value = false
  }
}

async function upgradeIndex(): Promise<void> {
  if (!(await ask('升级当前向量集合为 BM25 索引？', '系统会删除并重建集合，然后重新索引其中所有已发布文档。期间向量检索与 BM25 将短暂不可用。', '重建索引', true))) return
  indexBusy.value = true
  try {
    const out = await upgradeVectorIndex()
    const queued = Number(out.queued ?? 0)
    toast.success(queued ? `已开始重建 ${queued} 个版本` : '集合已是 BM25 结构，无需升级')
    await loadIndexStatus()
    await loadDocs()
  } catch (e) {
    toast.error(message(e, '升级索引失败'))
  } finally {
    indexBusy.value = false
  }
}

function toggleSearchKs(id: number): void {
  const idx = searchKsIds.value.indexOf(id)
  if (idx >= 0) searchKsIds.value.splice(idx, 1)
  else searchKsIds.value.push(id)
}

async function runSearch(): Promise<void> {
  searchError.value = ''
  searchResult.value = null
  if (!searchQuery.value.trim()) {
    searchError.value = '请填写检索词'
    return
  }
  if (!searchKsIds.value.length) {
    searchError.value = '请至少选择一个知识集'
    return
  }
  const topK = Number(searchTopK.value)
  if (!Number.isInteger(topK) || topK <= 0 || topK > 50) {
    searchError.value = 'Top K 需为 1–50 的整数'
    return
  }
  searchBusy.value = true
  try {
    searchResult.value = await searchKnowledge({
      knowledgeSetIds: [...searchKsIds.value],
      query: searchQuery.value.trim(),
      keywordWeight: manualWeight.value ? keywordPercent.value / 100 : undefined,
      topK,
    })
  } catch (e) {
    searchError.value = (e as { code?: string }).code === 'AUTH-1403'
      ? '当前角色无权检索所选知识库，请检查角色授权和知识库状态。' : message(e, '检索失败，请稍后重试')
  } finally {
    searchBusy.value = false
  }
}

async function downloadAttachment(docVersionId: number, title?: string): Promise<void> {
  downloadingId.value = docVersionId
  try {
    await downloadKnowledgeAttachment(docVersionId, title ? `${title}` : undefined)
    toast.success('原件已开始下载')
  } catch (e) {
    toast.error(message(e, '下载失败'))
  } finally {
    downloadingId.value = null
  }
}
</script>

<template>
  <div class="page page--workspace knowledge" :class="{ 'is-recall': !overview && toolOpen }">
    <header class="page-head">
      <div>
        <button v-if="!overview" class="kb-back" @click="overview = true"><AppIcon name="chevronLeft" :size="15" />知识库</button>
        <h1 class="page-title">{{ overview ? '知识库' : activeSet?.name || '全部文档' }}</h1>
      </div>
      <div v-if="canManage" class="head-actions">
        <BaseButton v-if="overview" type="primary" @click="openKsCreate">＋ 创建知识库</BaseButton>
        <BaseButton v-else type="primary" @click="openUpload">＋ 添加文档</BaseButton>
      </div>
    </header>

    <section v-if="overview" class="kb-directory">
      <div class="kb-filters">
        <label class="kb-search">
          <AppIcon name="search" :size="16" />
          <input v-model="ksFilter" type="search" placeholder="搜索名称或分类" aria-label="搜索知识库" />
        </label>
        <BaseButton v-if="canManage" @click="openCategoryManager">分类管理</BaseButton>
        <BaseButton @click="selectKs(null)">查看全部文档</BaseButton>
      </div>
      <ErrorState v-if="directoryError" :text="directoryError" @retry="loadSets" />
      <p v-else-if="directoryBusy" role="status">正在加载知识库…</p>
      <div v-else-if="filteredSets.length" class="kb-grid">
        <article v-for="s in filteredSets" :key="s.ksId" class="kb-item">
        <button class="kb-card" @click="selectKs(Number(s.ksId))">
          <span class="kb-book"><AppIcon name="doc" :size="21" /></span>
          <strong>{{ s.name }}</strong>
          <span class="kb-category">分类 · {{ s.category || '未分类' }}</span>
          <small>{{ s.documentCount ?? s.memberCount ?? 0 }} 篇文档{{ s.status === 'DISABLED' ? ' · 已停用' : '' }}</small>
        </button>
        <details v-if="canManage" class="kb-menu" name="knowledge-card-menu">
          <summary :aria-label="s.name + '的更多操作'"><MoreDots /></summary>
          <button @click="removeKs(s)">删除知识库</button>
        </details></article>
      </div>
      <EmptyState v-else :text="ksFilter ? '没有匹配的知识库' : canManage ? '还没有知识库，点击「创建知识库」开始添加资料。' : '暂无可访问的知识库，请联系管理员分配角色。'" />
    </section>
    <div v-else class="kb-work">
      <nav class="kb-nav" aria-label="知识库操作">
        <button :aria-pressed="!toolOpen" @click="toolOpen = false"><AppIcon name="doc" :size="16" />文档</button>
        <button :aria-pressed="toolOpen" @click="toolOpen = true"><AppIcon name="search" :size="16" />召回测试</button>
        <template v-if="activeSet && canManage">
          <button class="kb-settings" @click="openKsEdit(activeSet)"><AppIcon name="gear" :size="16" />知识库设置</button>
          <button @click="openKsMembers(activeSet)"><AppIcon name="table" :size="16" />管理成员文档</button>

        </template>
      </nav>
      <section v-if="!toolOpen" class="kb-content">
      <div class="ws-toolbar">
        <span class="ws-toolbar-label mono">共 {{ total }} 篇</span>
        <span class="spacer" />
        <select
          v-model="statusFilter"
          class="filter-select"
          aria-label="文档状态筛选"
          @change="page = 1; loadDocs()"
        >
          <option value="">全部状态</option>
          <option value="UPLOADED">已上传</option>
          <option value="PARSING">解析中</option>
          <option value="CHUNKING">分段中</option>
          <option value="INDEXING">索引中</option>
          <option value="PUBLISHED">启用</option>
          <option value="FAILED">失败</option>
          <option value="MANUAL_REVIEW">待人工复核</option>
          <option value="DEPRECATED">已下架</option>
        </select>
        <button class="ghost-action" type="button" @click="page = 1; loadDocs()">刷新</button>
        <button v-if="canManage" class="ghost-action" type="button" :disabled="indexBusy" @click="loadIndexStatus">
          索引状态
        </button>

      </div>

      <div v-if="indexStatus" class="index-status">
        <span class="index-dot" :class="{ ok: indexStatus.bm25Ready }" />
        <span>
          BM25：{{ indexStatus.bm25Ready ? '已启用' : (indexStatus.bm25Enabled ? '未就绪' : '已关闭') }}
          · 集合 <span class="mono">{{ indexStatus.collection || '未配置' }}</span>
          <template v-if="indexStatus.exists">
            · 维度 {{ indexStatus.dim ?? '—' }}
            · Milvus {{ indexStatus.rows }} 行 / 库内 {{ indexStatus.dbChunks }} 段
            <span v-if="indexStatus.drift" class="index-warn">（行数不一致，建议重建索引）</span>
          </template>
          <template v-else> · 集合尚未创建，下次入库自动按 BM25 建</template>
        </span>
        <button
          v-if="indexStatus.exists && !indexStatus.bm25Ready"
          class="ghost-action"
          type="button"
          :disabled="indexBusy"
          @click="upgradeIndex"
        >
          升级并重建 BM25
        </button>
        <button class="ghost-action" type="button" @click="indexStatus = null">收起</button>
      </div>

      <div class="ws-main-body">
        <ErrorState v-if="error" :text="error" @retry="loadDocs" />
        <BaseTable v-else :columns="columns" :rows="docs" row-key="docVersionId" :loading="loading">
          <template #cell-ksIds="{ value }">
            <span class="ks-tag">{{ ksNames(value as number[]) }}</span>
          </template>
          <template #cell-versionStatus="{ row }">
            <StatusTag
              :tone="docStateTone(row as KnowledgeDocumentRowDto)"
              :text="docStateText(row as KnowledgeDocumentRowDto)"
            />
          </template>
          <template #cell-publishedAt="{ value }">
            <span class="mono">{{ fmt(value as string | null) }}</span>
          </template>
          <template #cell-actions="{ row }">
            <div class="row-actions">
              <BaseButton v-if="canManage" @click="openChunkConfig(row as KnowledgeDocumentRowDto)">分段</BaseButton>
              <BaseButton v-if="canManage" @click="openCleanResult(row as KnowledgeDocumentRowDto)">清洗</BaseButton>
              <MoreActions v-if="canManage" :actions="documentActions(row as KnowledgeDocumentRowDto)" />
              <BaseButton v-else :loading="downloadingId === (row as KnowledgeDocumentRowDto).docVersionId"
                @click="downloadAttachment((row as KnowledgeDocumentRowDto).docVersionId, (row as KnowledgeDocumentRowDto).title)">
                下载原件
              </BaseButton>
            </div>
          </template>
          <template #empty>
            <EmptyState text="暂无知识文档，先上传文档或从文档目录导入" />
          </template>
        </BaseTable>

        <footer class="doc-pager">
          <span class="mono doc-total">共 {{ total }} 条 · 第 {{ page }} 页</span>
          <div class="doc-pager-btns">
            <button class="pager-btn" type="button" :disabled="page <= 1" @click="page -= 1; loadDocs()">上一页</button>
            <button class="pager-btn" type="button" :disabled="page * pageSize >= total" @click="page += 1; loadDocs()">下一页</button>
          </div>
        </footer>
      </div>

      </section>
      <section v-else class="kb-content">
        <div class="kb-test"><div class="kb-query">
          <label for="kb-query">查询文本</label>
          <textarea id="kb-query" v-model="searchQuery" rows="5" placeholder="输入一个问题，查看知识库召回的原文片段"></textarea>
          <label class="kb-custom"><input type="checkbox" v-model="manualWeight" /> 自定义混合检索权重</label>
          <label v-if="manualWeight" class="kb-weight">关键词 {{ keywordPercent }}% · 向量 {{ 100 - keywordPercent }}%
            <input type="range" min="0" max="100" v-model.number="keywordPercent" aria-label="关键词权重" />
            <small>本次按加权融合分排序，调整后点击「开始检索」。</small>
          </label>
          <BaseInput v-model="searchTopK" label="Top K" placeholder="8" />
          <div class="ks-picker">
            <span class="ks-label">检索范围</span>
            <label v-for="s in sets" :key="s.ksId" class="ks-chip">
              <input
                type="checkbox"
                :checked="searchKsIds.includes(s.ksId)"
                @change="toggleSearchKs(s.ksId)"
              />
              {{ s.name }}
            </label>
            <span v-if="!sets.length" class="hint">暂无可用知识库</span>
          </div>
          <BaseButton type="primary" class="search-submit" :loading="searchBusy" @click="runSearch">
            开始检索
          </BaseButton>

          <p v-if="searchError" class="err" role="alert">{{ searchError }}</p>

          </div>
          <div class="kb-results" aria-live="polite">
          <h3>召回结果</h3>
          <template v-if="searchResult">
            <p class="hint">
              命中 {{ searchResult.total }} 条 · 引用 {{ searchResult.citations.length }} 条
              <span v-if="keywordSourceLabel"> · 关键词：{{ keywordSourceLabel }}</span>
              <span v-if="rerankLabel"> · {{ rerankLabel }}</span>
              <span v-if="searchResult.degraded.length"> · 降级通道：{{ searchResult.degraded.join(', ') }}</span>
            </p>
            <div v-if="searchResult.citations.length" class="cite-list">
              <article v-for="(c, i) in searchResult.citations" :key="c.chunkId" class="cite">
                <header class="cite-head">
                  <span class="cite-rank">{{ i + 1 }}</span>
                  <strong>{{ c.docName }}</strong>
                  <BaseButton
                    :loading="downloadingId === c.documentVersionId"
                    @click="downloadAttachment(c.documentVersionId, c.docName)"
                  >下载原文</BaseButton>
                </header>
                <div class="cite-meta">
                  <span>版本 {{ c.version }} · 第 {{ c.chunkSeq }} 段</span>
                  <template v-if="scoreByChunk.has(c.chunkId)">
                    <span>融合分 <b>{{ scoreByChunk.get(c.chunkId)?.rrfScoreBeforeRerank ?? scoreByChunk.get(c.chunkId)?.rrfScore }}</b></span>
                    <span v-if="scoreByChunk.get(c.chunkId)?.rerankScore != null">重排分 <b>{{ scoreByChunk.get(c.chunkId)?.rerankScore }}</b></span>
                  </template>
                </div>
                <p v-if="c.sectionPath" class="cite-path">{{ c.sectionPath }}</p>
                <div class="cite-body" v-html="renderMarkdown(c.snippet || '')"></div>
              </article>
            </div>
            <EmptyState v-else text="没有命中内容（可换关键词或检查知识库成员）" />
            <details v-if="searchResult.items.length" class="raw-items">
              <summary>原始命中片段（{{ searchResult.items.length }}）</summary>
              <div v-for="it in searchResult.items" :key="it.chunkId" class="raw-item">
                <span class="mono">#{{ it.chunkId }} · RRF {{ it.rrfScore }}<template v-if="it.rerankScore != null"> → 重排 {{ it.rerankScore }}</template> · {{ it.channels.join('/') }}</span>
                <p>{{ it.content }}</p>
              </div>
            </details>
          </template>
          <p v-else-if="!searchError" class="kb-empty">
            <AppIcon name="search" :size="28" />
            {{ searchBusy ? '正在检索…' : '检索后，这里会显示命中片段和得分' }}
          </p>
          </div></div>
      </section>
    </div>

    <!-- 新建 / 编辑知识库：基础信息 · 检索策略 · 成员文档（知识集能力已并入） -->
    <BaseDrawer
      v-model:open="ksOpen"
      :title="ksEditing ? `知识库配置 · ${ksEditing.name}` : '新建知识库'"
      :width="840"
    >
      <div class="ks-drawer">
        <nav v-if="ksEditing" class="ks-tabs" role="tablist">
          <button type="button" :class="{ on: ksTab === 'basic' }" @click="switchKsTab('basic')">
            基础信息
          </button>
          <button type="button" :class="{ on: ksTab === 'policy' }" @click="switchKsTab('policy')">
            检索策略
          </button>
          <button
            v-if="ksEditing"
            type="button"
            :class="{ on: ksTab === 'members' }"
            @click="switchKsTab('members')"
          >
            成员文档 <span class="tab-count">{{ ksEditing.documentCount ?? ksEditing.memberCount ?? 0 }}</span>
          </button>
        </nav>

        <section v-if="ksTab === 'basic'" class="form">
          <h3 v-if="!ksEditing">基础信息</h3>
          <BaseInput v-model="ksForm.name" label="知识库名称" placeholder="如：运维手册" />
          <label class="field-inline">
            <span class="label">分类</span>
            <select v-model="ksForm.categoryId">
              <option :value="null">未分类</option>
              <option v-for="c in categories" :key="c.categoryId" :value="c.categoryId">
                {{ c.name }}
              </option>
            </select>
          </label>
          <div v-if="ksEditing" class="switch-field">
            <span>状态</span>
            <BaseSwitch
              :model-value="ksForm.status === 'ACTIVE'"
              :disabled="ksEditing.status === 'ACTIVE' && !!ksEditing.assistantRefCount"
              label="知识库启用状态"
              @change="(v: boolean) => (ksForm.status = v ? 'ACTIVE' : 'DISABLED')"
            />
            <em>{{ ksForm.status === 'ACTIVE' ? '启用' : '停用' }}</em>
          </div>
          <p v-if="ksEditing?.assistantRefCount && ksEditing.status === 'ACTIVE'" class="hint">
            {{ ksEditing.assistantRefCount }} 个智能体配置正在引用此库。请在
            <RouterLink to="/assistant-config">智能体发布</RouterLink>中解除知识库绑定并更新发布，再回来停用。
          </p>
          <p v-if="ksError" class="err" role="alert">{{ ksError }}</p>
        </section>

        <section v-if="!ksEditing || ksTab === 'policy'" class="form">
          <h3>检索策略</h3>
          <p class="hint">对本知识库的问答与检索测试生效。</p>
          <section v-for="group in ksPolicyGroups" :key="group.title" class="policy-group">
            <header>
              <strong>{{ group.title }}</strong>
              <span>{{ group.hint }}</span>
            </header>
            <div class="policy-grid">
              <template v-for="f in group.fields" :key="f.key">
                <label v-if="f.type === 'bool'" class="policy-item switch">
                  <span class="policy-label">{{ KS_POLICY_LABELS[f.key] ?? f.key }}</span>
                  <span class="switch-row">
                    <input
                      type="checkbox"
                      :checked="Boolean(ksPolicy[f.key])"
                      @change="setKsPolicyBool(f.key, $event)"
                    />
                    <em>{{ ksPolicy[f.key] ? '开启' : '关闭' }}</em>
                  </span>
                </label>
                <label v-else class="policy-item">
                  <span class="policy-label">{{ KS_POLICY_LABELS[f.key] ?? f.key }}</span>
                  <span class="number-row">
                    <input
                      type="number"
                      :value="Number(ksPolicy[f.key])"
                      :min="f.min ?? undefined"
                      :max="f.max ?? undefined"
                      :step="f.type === 'float' ? 0.05 : 1"
                      @input="setKsPolicyNumber(f.key, $event)"
                    />
                    <em v-if="f.min != null || f.max != null">{{ f.min }} ~ {{ f.max }}</em>
                  </span>
                </label>
              </template>
            </div>
          </section>
          <p v-if="!ksPolicyGroups.length" class="hint">
            策略字段目录暂不可用，保存时保留当前策略不变。
          </p>
          <p v-if="ksError" class="err" role="alert">{{ ksError }}</p>
        </section>

        <section v-if="ksTab === 'members'" class="members-tab">
          <p class="hint">挂载决定哪些文档版本属于本库；移除只解除归属。</p>
          <div class="add-row">
            <label class="select-field grow">
              <span>挂载文档版本</span>
              <select v-model="pickedVersion">
                <option value="">选择文档</option>
                <option v-for="d in availableDocs" :key="d.docVersionId" :value="String(d.docVersionId)">
                  {{ d.title }}（{{ labelOf(DOC_TYPE_LABELS, d.docType) }} · v{{ d.version }} ·
                  {{ labelOf(DOC_STATUS_LABELS, d.versionStatus) }}）
                </option>
              </select>
            </label>
            <BaseButton
              type="primary"
              :loading="addingMember"
              :disabled="!pickedVersion"
              @click="addMember"
            >
              挂载
            </BaseButton>
            <BaseButton @click="loadMembers">刷新</BaseButton>
          </div>
          <p v-if="memberLoading" class="hint">加载中…</p>
          <p v-if="memberError" class="err" role="alert">{{ memberError }}</p>
          <EmptyState v-if="!memberLoading && !members.length" text="该知识库还没有成员文档，可从上方选择文档挂载" />
          <BaseTable
            v-else
            :columns="memberColumns"
            :rows="members"
            :loading="memberLoading"
            row-key="memberId"
          >
            <template #cell-versionStatus="{ value }">
              <StatusTag :tone="tone(String(value))" :text="labelOf(DOC_STATUS_LABELS, value)" />
            </template>
            <template #cell-publishedAt="{ value }">
              <span class="mono">{{ fmt(value as string | null) }}</span>
            </template>
            <template #cell-actions="{ row }">
              <BaseButton type="danger" @click.stop="removeMember(row as KnowledgeSetMemberDto)">
                移除
              </BaseButton>
            </template>
          </BaseTable>
        </section>
      </div>
      <template #footer>
        <BaseButton @click="ksOpen = false">{{ ksTab === 'members' ? '关闭' : '取消' }}</BaseButton>
        <BaseButton v-if="ksTab !== 'members'" type="primary" :loading="ksSaving" @click="saveKs">
          {{ ksEditing ? '保存修改' : '创建' }}
        </BaseButton>
      </template>
    </BaseDrawer>

    <!-- 分类管理：统一维护分类字典（新建/改名/启停/删除），知识库表单只能从这里选 -->
    <BaseDrawer v-model:open="categoryOpen" title="知识库分类管理" :width="620">
      <div class="cat-manager">
        <div class="cat-create">
          <BaseInput v-model="newCategoryName" label="新建分类" placeholder="如：运维手册 / 故障案例" />
          <BaseButton type="primary" :loading="newCategoryBusy" @click="addCategory">新建</BaseButton>
        </div>
        <p v-if="categoryError" class="err" role="alert">{{ categoryError }}</p>
        <p v-if="categoryBusy" class="hint">正在加载分类…</p>
        <p v-else-if="!categories.length" class="hint">还没有分类。分类用于给知识库归类，便于查找与整库授权。</p>
        <table v-else class="cat-table">
          <thead>
            <tr>
              <th>分类名称</th>
              <th>知识库</th>
              <th>状态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="c in categories" :key="c.categoryId">
              <td>
                <input
                  v-model="categoryNames[c.categoryId]"
                  class="cat-name-input"
                  :aria-label="`分类名称 ${c.name}`"
                  @keyup.enter="renameCategory(c)"
                  @blur="renameCategory(c)"
                />
              </td>
              <td class="mono">{{ c.ksCount }}</td>
              <td>
                <BaseSwitch
                  :model-value="c.status === 'ACTIVE'"
                  :label="`分类 ${c.name} 启用状态`"
                  @change="toggleCategory(c)"
                />
                <em class="cat-status">{{ c.status === 'ACTIVE' ? '启用' : '停用' }}</em>
              </td>
              <td>
                <BaseButton
                  :disabled="c.ksCount > 0"
                  :title="c.ksCount > 0 ? '仍有知识库使用该分类，先改分类再删除' : '删除分类'"
                  @click="removeCategory(c)"
                >
                  删除
                </BaseButton>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <template #footer>
        <BaseButton @click="categoryOpen = false">关闭</BaseButton>
      </template>
    </BaseDrawer>

    <!-- 上传（三步向导：分段模式 → 文件 → 确认） -->
    <BaseDrawer v-model:open="uploadOpen" title="上传知识文档" :width="uploadStep === 2 ? 1060 : 620">
      <div class="form">
        <ol class="wizard-steps">
          <li :class="{ on: uploadStep === 1, done: uploadStep > 1 }"><b>1</b>选择文件</li>
          <li :class="{ on: uploadStep === 2, done: uploadStep > 2 }"><b>2</b>分段与清洗</li>
          <li :class="{ on: uploadStep === 3 }"><b>3</b>确认上传</li>
        </ol>

        <div v-if="uploadStep === 2" class="upload-preview"><div class="form">
          <p class="hint">先确定这段知识怎么切分。分段方式会随文档版本保存，后续重切沿用同一配置。</p>
          <div class="mode-cards">
            <button
              v-for="m in chunkOptions?.modes ?? [
                { value: 'PARENT_CHILD', label: '父子分段', description: '父段保留章节全文，子段用于检索，命中后回填上下文' },
                { value: 'GENERAL', label: '通用分段', description: '按分隔符切成等长片段，结构简单，适合短文档' },
              ]"
              :key="m.value"
              type="button"
              class="mode-card"
              :class="{ on: chunkForm.mode === m.value }"
              @click="chunkForm.mode = m.value as ChunkConfigDto['mode']"
            >
              <strong>{{ m.label }}</strong>
              <span>{{ m.description }}</span>
            </button>
          </div>

          <label class="field-inline">
            <span class="label">分段符</span>
            <select v-model="chunkForm.separatorPreset" @change="onSeparatorChange">
              <option
                v-for="p in chunkOptions?.separatorPresets ?? [
                  { value: 'PARAGRAPH', label: '按段落（空行）', separator: '\n\n' },
                  { value: 'LINE', label: '按换行', separator: '\n' },
                  { value: 'SENTENCE', label: '按句号', separator: '。' },
                  { value: 'CUSTOM', label: '自定义', separator: '' },
                ]"
                :key="p.value"
                :value="p.value"
              >
                {{ p.label }}
              </option>
            </select>
          </label>
          <div v-if="chunkForm.separatorPreset === 'CUSTOM'" class="field-inline">
            <span class="label">自定义分段符（最多 8 个字符）</span>
            <input
              v-model="customSeparator"
              maxlength="8"
              class="text-input"
              placeholder="例如：；"
              @input="onCustomSeparator"
            />
          </div>

          <div class="grid-2">
            <label class="field-inline">
              <span class="label">每段最大字数</span>
              <input v-model.number="chunkForm.chunkSize" type="number" min="32" max="4096" class="text-input" />
            </label>
            <label class="field-inline">
              <span class="label">相邻段重叠字数</span>
              <input v-model.number="chunkForm.overlap" type="number" min="0" :max="Math.floor(chunkForm.chunkSize / 2)" class="text-input" />
            </label>
          </div>
          <p class="hint">{{ chunkSummary }}</p>

          <div class="clean-section">
            <label class="field-inline">
              <span class="label">清洗策略</span>
              <select v-model="cleanStrategy">
                <option v-for="s in cleanStrategies" :key="s.value" :value="s.value">
                  {{ s.label }}
                </option>
                <option value="STRATEGY">自定义策略库（在「知识加工」维护）</option>
              </select>
            </label>
            <p class="hint">{{ cleanStrategies.find((s) => s.value === cleanStrategy)?.desc ?? '' }}</p>

            <template v-if="cleanStrategy === 'STRATEGY'">
              <label class="field-inline">
                <span class="label">选择清洗策略</span>
                <select v-model="cleanStrategyId">
                  <option :value="null" disabled>请选择清洗策略</option>
                  <option
                    v-for="s in usableCleanLibrary"
                    :key="s.cleanStrategyId"
                    :value="s.cleanStrategyId"
                  >
                    {{ s.name }} · {{ s.stepSummary }}
                  </option>
                </select>
              </label>
              <p v-if="!usableCleanLibrary.length" class="hint">
                还没有可用的自定义策略，先在「管理中心 → 知识加工」创建；也可以切换回内置清洗口径。
              </p>
              <p v-else class="hint">
                步骤：{{ cleanLibrary.find((s) => s.cleanStrategyId === cleanStrategyId)?.stepSummary || '未选择' }}
              </p>
              <p v-if="selectedUploadCleanDisabled" class="clean-warn" role="status">
                当前所选清洗策略已停用，运行时会回退 STANDARD 标准清洗；请重新选择启用策略或切换回内置清洗口径。
              </p>
            </template>

            <template v-if="cleanStrategy === 'CUSTOM'">
              <div class="field-inline">
                <span class="label">自定义替换规则（正则 → 替换为）</span>
                <div v-for="(rule, idx) in customCleanRules" :key="idx" class="clean-rule-row">
                  <input v-model="rule.pattern" class="text-input" placeholder="正则表达式" />
                  <input v-model="rule.replacement" class="text-input" placeholder="替换为（可空）" />
                  <button type="button" class="btn-ghost" @click="customCleanRules.splice(idx, 1)">删除</button>
                </div>
                <button type="button" class="btn-ghost" @click="customCleanRules.push({ pattern: '', replacement: '' })">+ 添加规则</button>
              </div>
              <label class="field-inline">
                <span class="label">排除行模式（逗号分隔的正则，命中行被删除）</span>
                <input v-model="excludePatterns" class="text-input" placeholder="例如：^目录$,^附录" />
              </label>
            </template>
          </div>
        </div><aside class="preview-pane">
            <h3>分段预览</h3><p>{{ uploadFile?.name }}</p>
            <BaseButton :loading="previewBusy" @click="previewChunks">预览分段</BaseButton>
            <p v-if="previewError" role="alert" class="err">{{ previewError }}</p>
            <template v-if="previewResult">
              <p>共 {{ previewResult.total }} 段 · 展示前 {{ previewResult.chunks.length }} 段</p>
              <p v-for="warning in previewResult.warnings" :key="warning">{{ warning }}</p>
              <article v-for="(chunk,i) in previewResult.chunks" :key="i">
                <strong>{{ i+1 }} · {{ chunk.child ? '子段' : chunkForm.mode === 'GENERAL' ? '文本段' : '父段' }} · {{ chunk.chars }} 字</strong>
                <p>{{ chunk.text }}{{ chunk.chars > 1200 ? '…' : '' }}</p>
              </article>
            </template>
            <p v-else-if="!previewBusy && !previewError">调整参数后点击预览，检查本次文件的切分效果。</p>
          </aside></div>

        <template v-else-if="uploadStep === 1">
          <label class="field-inline">
            <span class="label">文件（md / pdf / docx / xlsx / html / 图片）</span>
            <input type="file" accept=".md,.pdf,.docx,.xlsx,.html,.htm,.png,.jpg,.jpeg,.bmp,.tiff,.webp" @change="pickFile" />
          </label>
          <span v-if="uploadFile" class="hint">已选择 {{ uploadFile.name }}</span>
          <BaseInput v-model="uploadTitle" label="标题（可选，默认取文件名）" />
          <div class="field-inline">
            <span class="label">归入知识库（可多选，留空表示稍后再归库）</span>
            <div v-if="sets.length" class="ks-picks">
              <label v-for="s in sets" :key="s.ksId" class="ks-pick">
                <input
                  type="checkbox"
                  :checked="parseIds(uploadKs).includes(Number(s.ksId))"
                  @change="toggleUploadKs(Number(s.ksId))"
                />
                <span>{{ s.name }}</span>
              </label>
            </div>
            <p v-else class="hint">暂无知识库，可先在顶部「新建知识库」，或直接上传后再归库。</p>
          </div>
          <p class="hint">原件入 MinIO 原件桶，随后排队解析 → 分段 → 向量化 → 发布。</p>
        </template>

        <template v-else>
          <dl class="confirm">
            <dt>文件</dt><dd>{{ uploadFile?.name ?? '—' }}</dd>
            <dt>标题</dt><dd>{{ uploadTitle.trim() || uploadFile?.name?.replace(/\.[^.]+$/, '') || '—' }}</dd>
            <dt>知识库</dt><dd>{{ parseIds(uploadKs).length ? parseIds(uploadKs).map(ksName).join('、') : '不归库（稍后加入）' }}</dd>
            <dt>分段模式</dt><dd>{{ modeLabel }}</dd>
            <dt>分段符</dt><dd>{{ separatorLabel }}<span v-if="chunkForm.separatorPreset === 'CUSTOM'" class="mono">（{{ chunkForm.separator }}）</span></dd>
            <dt>每段上限</dt><dd>{{ chunkForm.chunkSize }} 字<span v-if="chunkForm.overlap">，重叠 {{ chunkForm.overlap }} 字</span></dd>
          </dl>
          <p class="hint">上传后进入解析/索引队列；成功后可在文档列表点“分段”查看实际父/子段数量。</p>
        </template>

        <p v-if="uploadError" class="err" role="alert">{{ uploadError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="uploadOpen = false">取消</BaseButton>
        <BaseButton v-if="uploadStep > 1" @click="prevUploadStep">上一步</BaseButton>
        <BaseButton v-if="uploadStep < 3" type="primary" @click="nextUploadStep">下一步</BaseButton>
        <BaseButton v-else type="primary" :loading="uploadBusy" @click="doUpload">上传并处理</BaseButton>
      </template>
    </BaseDrawer>

    <!-- 清洗结果回看（M4-47） -->
    <BaseDrawer v-model:open="cleanResultOpen" title="清洗结果回看" :width="920">
      <div class="form">
        <p v-if="cleanResultBusy" class="hint">读取中…</p>
        <ErrorState v-else-if="cleanResultError" :text="cleanResultError" @retry="retryCleanResult" />
        <template v-else-if="cleanResult">
          <dl class="confirm">
            <dt>文档</dt><dd>{{ cleanResultTarget?.title ?? '—' }}</dd>
            <dt>版本状态</dt><dd>{{ labelOf(DOC_STATUS_LABELS, cleanResult.status) }}</dd>
            <dt>清洗策略</dt><dd>{{ cleanResultView?.displayText || cleanStrategyText }}</dd>
            <dt>字符变化</dt>
            <dd>
              <template v-if="cleanResult.rawChars != null">
                {{ cleanResult.rawChars }} → {{ cleanResult.cleanChars }} 字
                <span v-if="cleanReductionPct != null" class="clean-reduce">减少 {{ cleanReductionPct }}%</span>
              </template>
              <template v-else>{{ cleanResult.cleanChars }} 字（旧文档未记录清洗前字数）</template>
            </dd>
            <dt>章节 / 父段</dt><dd>{{ cleanResult.sectionCount }} 节 · {{ cleanResult.chunkTotal }} 个父段</dd>
            <dt>快照时间</dt><dd>{{ cleanResult.savedAt ? fmt(cleanResult.savedAt) : '—' }}</dd>
          </dl>
          <p v-if="cleanResultView?.fallbackWarning" class="clean-warn" role="status">
            清洗策略回退：{{ cleanResultView.fallbackWarning }}
          </p>
          <p v-if="cleanResult.note" class="hint">{{ cleanResult.note }}</p>
          <p v-if="cleanResult.truncated" class="hint">
            正文超过快照上限（约 120 万字），此处只展示前部；检索仍使用完整分段。
          </p>
          <p v-if="cleanResultWarnings.length" class="clean-warn">
            清洗告警：{{ cleanResultWarnings.join('；') }}
          </p>

          <section v-if="cleanResult.stepTrace?.length" class="clean-trace">
            <div class="trace-title">执行步骤（{{ cleanResult.stepTrace.length }} 步）</div>
            <ol>
              <li v-for="(t, i) in cleanResult.stepTrace" :key="i">{{ t }}</li>
            </ol>
          </section>

          <section class="clean-result">
            <aside class="clean-nav">
              <button type="button" :class="{ on: cleanSectionIndex < 0 }" @click="cleanSectionIndex = -1">
                全文 <span>{{ cleanResult.cleanChars }} 字</span>
              </button>
              <button
                v-for="(sec, idx) in cleanResult.sections"
                :key="idx"
                type="button"
                :class="{ on: cleanSectionIndex === idx }"
                @click="cleanSectionIndex = idx"
              >
                {{ sec.sectionPath || `第 ${idx + 1} 节` }} <span>{{ sec.chars }} 字</span>
              </button>
            </aside>
            <div class="clean-body">
              <header class="clean-body-head">
                <span>{{ cleanSectionIndex < 0 ? '清洗后全文' : cleanResult.sections[cleanSectionIndex]?.sectionPath }}</span>
                <BaseButton :disabled="!cleanShownText" @click="copyCleanText">复制正文</BaseButton>
              </header>
              <pre class="clean-text">{{ cleanShownText || '（空）' }}</pre>
            </div>
          </section>
        </template>
      </div>
    </BaseDrawer>

    <!-- 分段明细 + 配置查看 / 重切 -->
    <BaseDrawer v-model:open="chunkOpen" title="分段明细与配置" :width="780">
      <div class="form">
        <p v-if="chunkBusy && !chunkDetail" class="hint">读取中…</p>
        <template v-if="chunkDetail">
          <dl class="confirm">
            <dt>文档</dt><dd>{{ chunkTarget?.title ?? '—' }}</dd>
            <dt>版本状态</dt><dd>{{ labelOf(DOC_STATUS_LABELS, chunkDetail.status) }}</dd>
            <dt>已落库</dt><dd>{{ chunkDetail.chunkTotal }} 段（父段 {{ chunkDetail.parentChunks }} / 子段 {{ chunkDetail.childChunks }}）</dd>
            <dt>当前配置</dt>
            <dd>
              {{ chunkModeLabel(chunkDetail.chunkConfig.mode) }}
              · 每段 ≤ {{ chunkDetail.chunkConfig.chunkSize }} 字
            </dd>
          </dl>
          <p v-if="chunkAdjustmentText" class="clean-warn" role="status">
            分段模式回退：{{ chunkAdjustmentText }}
          </p>

          <section class="chunk-section">
            <header class="chunk-head">
              <strong>分段明细</strong>
              <div class="chunk-search">
                <input
                  v-model="chunkKeyword"
                  class="text-input"
                  placeholder="搜索分段内容"
                  @keyup.enter="loadChunks(true)"
                />
                <BaseButton :loading="chunkListBusy" @click="loadChunks(true)">搜索</BaseButton>
              </div>
            </header>
            <p v-if="chunkListError" class="err" role="alert">{{ chunkListError }}</p>
            <p v-if="!chunkListBusy && !chunkTotal" class="hint">
              暂无分段：文档还在解析/索引中，或尚未切分完成。发布后仍可在这里查看和修改每一段。
            </p>
            <article v-for="g in chunkGroups" :key="g.chunkId" class="chunk-group">
              <header
                class="chunk-group-head"
                role="button"
                tabindex="0"
                @click="toggleChunkGroup(g.chunkId)"
                @keydown.enter.prevent="toggleChunkGroup(g.chunkId)"
              >
                <span class="chunk-caret">{{ isChunkCollapsed(g.chunkId) ? '▸' : '▾' }}</span>
                <span class="chunk-kind">父段</span>
                <span class="mono">#{{ g.seq }}</span>
                <span v-if="g.sectionPath" class="chunk-path">{{ g.sectionPath }}</span>
                <span class="chunk-meta">
                  {{ g.chars }} 字 · {{ g.childTotal }} 个子段
                </span>
              </header>
              <template v-if="!isChunkCollapsed(g.chunkId)">
                <div class="chunk-parent-body">
                  <template v-if="editingChunkId === g.chunkId">
                    <textarea v-model="editingContent" class="chunk-editor" rows="6" maxlength="8000" />
                    <div class="chunk-actions">
                      <span class="hint">保存后会重新分词并向量化，检索立即使用新内容。</span>
                      <BaseButton :disabled="savingChunk" @click="cancelEditChunk">取消</BaseButton>
                      <BaseButton type="primary" :loading="savingChunk" @click="saveChunkEdit">
                        保存
                      </BaseButton>
                    </div>
                  </template>
                  <p v-else class="chunk-text">{{ g.content }}</p>
                  <div v-if="editingChunkId !== g.chunkId" class="chunk-parent-actions">
                    <BaseButton @click="startEditChunk(g)">编辑父段</BaseButton>
                  </div>
                </div>
                <div v-if="g.children.length" class="chunk-children">
                  <p class="hint chunk-children-title">子段（检索命中单位 · {{ g.children.length }}）</p>
                  <article v-for="c in g.children" :key="c.chunkId" class="chunk-item child">
                    <header>
                      <span class="mono">#{{ c.seq }}</span>
                      <span class="chunk-kind">子段</span>
                      <span class="chunk-meta">
                        {{ c.chars }} 字 · {{ vectorStateLabel(c.vectorState) }}
                      </span>
                      <BaseButton v-if="editingChunkId !== c.chunkId" @click="startEditChunk(c)">
                        编辑
                      </BaseButton>
                    </header>
                    <template v-if="editingChunkId === c.chunkId">
                      <textarea v-model="editingContent" class="chunk-editor" rows="6" maxlength="8000" />
                      <div class="chunk-actions">
                        <span class="hint">保存后会重新分词并向量化，检索立即使用新内容。</span>
                        <BaseButton :disabled="savingChunk" @click="cancelEditChunk">取消</BaseButton>
                        <BaseButton type="primary" :loading="savingChunk" @click="saveChunkEdit">
                          保存
                        </BaseButton>
                      </div>
                    </template>
                    <p v-else class="chunk-text">{{ c.content }}</p>
                  </article>
                </div>
                <p v-else class="hint chunk-children-title">（该父段无子段）</p>
              </template>
            </article>
            <footer v-if="chunkTotal > chunkPageSize" class="chunk-pager">
              <span>共 {{ chunkTotal }} 个父段 · 第 {{ chunkPage }}/{{ chunkTotalPages }} 页</span>
              <div>
                <button
                  class="pager-btn"
                  type="button"
                  :disabled="chunkPage <= 1"
                  @click="goChunkPage(chunkPage - 1)"
                >
                  上一页
                </button>
                <button
                  class="pager-btn"
                  type="button"
                  :disabled="chunkPage >= chunkTotalPages"
                  @click="goChunkPage(chunkPage + 1)"
                >
                  下一页
                </button>
              </div>
            </footer>
          </section>

          <section class="chunk-section">
            <header class="chunk-head"><strong>重新切分</strong></header>
            <p v-if="!chunkEditable" class="hint">
              当前状态不可修改分段配置；仅失败、待人工复核或索引过期时可重切。已发布文档请上传新版本；
              单段内容可直接在上方“编辑”。
            </p>
            <template v-else>
              <div class="mode-cards">
                <button
                  v-for="m in chunkOptions?.modes ?? []"
                  :key="m.value"
                  type="button"
                  class="mode-card"
                  :class="{ on: chunkForm.mode === m.value }"
                  @click="chunkForm.mode = m.value as ChunkConfigDto['mode']"
                >
                  <strong>{{ m.label }}</strong>
                  <span>{{ m.description }}</span>
                </button>
              </div>
              <label class="field-inline">
                <span class="label">分段符</span>
                <select v-model="chunkForm.separatorPreset" @change="onSeparatorChange">
                  <option v-for="p in chunkOptions?.separatorPresets ?? []" :key="p.value" :value="p.value">
                    {{ p.label }}
                  </option>
                </select>
              </label>
              <div v-if="chunkForm.separatorPreset === 'CUSTOM'" class="field-inline">
                <span class="label">自定义分段符（最多 8 个字符）</span>
                <input v-model="customSeparator" maxlength="8" class="text-input" @input="onCustomSeparator" />
              </div>
              <div class="grid-2">
                <label class="field-inline">
                  <span class="label">每段最大字数</span>
                  <input v-model.number="chunkForm.chunkSize" type="number" min="32" max="4096" class="text-input" />
                </label>
                <label class="field-inline">
                  <span class="label">相邻段重叠字数</span>
                  <input v-model.number="chunkForm.overlap" type="number" min="0" :max="Math.floor(chunkForm.chunkSize / 2)" class="text-input" />
                </label>
              </div>
              <p class="hint">保存后会清空当前分段并重新排队切分/索引，检索结果以新切分为准。</p>
            </template>
          </section>
        </template>
        <p v-if="chunkError" class="err" role="alert">{{ chunkError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="chunkOpen = false">关闭</BaseButton>
        <BaseButton v-if="chunkEditable" type="primary" :loading="chunkBusy" @click="saveChunkConfig">保存并重切</BaseButton>
      </template>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.knowledge {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.page-kicker {
  margin-bottom: 6px;
  color: var(--acc);
  font: 9.5px/1 var(--font-mono);
  letter-spacing: 0.18em;
  text-transform: uppercase;
}
.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: flex-end;
}
.ws-empty {
  padding: 14px 10px;
  color: var(--text-muted);
  font-size: 11.5px;
}
.ks-picker {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 14px;
  margin-bottom: 10px;
}
.ks-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(212px, 1fr));
  gap: 9px;
}
.ks-card {
  position: relative;
  min-height: 92px;
  padding: 13px 14px;
  border: 1px solid var(--glass-line-soft);
  border-radius: 13px;
  background: rgba(255, 255, 255, 0.026);
  box-shadow: var(--edge);
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  cursor: pointer;
  text-align: left;
  transition: border-color 0.2s ease, background 0.2s ease, transform 0.2s var(--ease-premium);
}
.ks-card:hover {
  border-color: rgba(145, 168, 204, 0.34);
  background: rgba(145, 168, 204, 0.07);
  transform: translateY(-1px);
}
.ks-card.on {
  border-color: rgba(145, 168, 204, 0.5);
  background: linear-gradient(150deg, rgba(145, 168, 204, 0.17), rgba(145, 168, 204, 0.06));
  box-shadow: var(--edge-strong), 0 8px 20px rgba(48, 105, 230, 0.18);
}
.ks-name {
  max-width: calc(100% - 74px);
  font-size: 13px;
  font-weight: 650;
  color: var(--txt);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ks-meta {
  font-size: 11px;
  color: var(--txt-3);
}
.ks-count {
  margin-top: auto;
  font-size: 10px;
  color: var(--txt-2);
}
.ks-actions {
  position: absolute;
  top: 10px;
  right: 10px;
  display: flex;
  gap: 2px;
  opacity: 0;
  transition: opacity 0.18s ease;
}
.ks-card:hover .ks-actions,
.ks-card.on .ks-actions {
  opacity: 1;
}
.ks-act {
  padding: 2px 6px;
  border-radius: 6px;
  font-size: 10.5px;
  color: var(--txt-3);
  cursor: pointer;
}
.ks-act:hover {
  background: rgba(255, 255, 255, 0.08);
  color: var(--txt);
}
.ks-act.danger:hover {
  color: var(--sev);
  background: rgba(255, 90, 80, 0.1);
}
.ks-tag {
  font-size: 11px;
  color: var(--txt-2);
}
.doc-pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 12px;
}
.doc-total {
  font-size: 10.5px;
  color: var(--txt-3);
}
.doc-pager-btns {
  display: flex;
  gap: 7px;
}
.pager-btn {
  height: 28px;
  padding: 0 12px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.03);
  color: var(--txt-2);
  font-size: 11.5px;
}
.pager-btn:hover:not(:disabled) {
  border-color: var(--line-strong);
  background: rgba(255, 255, 255, 0.06);
  color: var(--txt);
}
.pager-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
.ks-label {
  font-size: 11.5px;
  color: var(--txt-3);
}
.ks-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  padding: 3px 9px;
  border: 1px solid var(--line);
  border-radius: 999px;
  color: var(--txt-2);
  background: rgba(255, 255, 255, 0.025);
}
.cite-list { display: grid; gap: 14px; min-width: 0; }
.cite {
  min-width: 0;
  padding: clamp(14px, 1.25vw, 21px);
  border-radius: 14px;
  background: var(--panel);
  border: 1px solid var(--line);
}
.cite-head { display: grid; align-items: center; grid-template-columns: auto minmax(0, 1fr) auto; gap: 10px; }
.cite-head strong { font-size: 16px; line-height: 1.5; color: var(--txt-strong); }
.cite-rank {
  display: grid; place-items: center; width: 26px; height: 26px;
  background: var(--raised); color: var(--acc); border-radius: 8px; font-weight: 650;
}
.cite-meta { display: flex; flex-wrap: wrap; gap: 6px 18px; margin-top: 10px; font-size: 13px; color: var(--txt-2); }
.cite-meta b { color: var(--acc); font-variant-numeric: tabular-nums; }
.cite-path { margin: 8px 0 0; font-size: 13px; color: var(--txt-2); line-height: 1.6; }
.cite-body { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line); color: var(--txt); font-size: 15px; line-height: 1.8; }
.cite-body :deep(:is(p,ul,ol,pre,blockquote,h1,h2,h3,h4)) { margin: 0 0 .55em; font-size: inherit; }
.cite-body :deep(:last-child) { margin-bottom: 0; }
.cite-body :deep(:is(ol,ul)) { padding-inline-start: 1.6em; }
.cite-body :deep(li + li) { margin-top: 5px; }
.cite-body :deep(pre) { white-space: pre-wrap; }
.cite-body :deep(a) { color: var(--acc); }
.cite-body :deep(.md-table-wrap) { overflow-x: auto; border-radius: 9px; border: 1px solid var(--line); }
.cite-body :deep(table) { width: 100%; border-collapse: collapse; font-size: 14px; line-height: 1.65; }
.cite-body :deep(:is(th,td)) { min-width: 7em; padding: 9px 12px; text-align: left; vertical-align: top; }
.cite-body :deep(th) { background: var(--raised); }
.cite-body :deep(td) { border-top: 1px solid var(--line); }
.raw-items {
  margin-top: 10px;
  font-size: 14px;
  color: var(--txt-3);
}
.raw-item {
  border-top: 1px dashed var(--line);
  padding: 7px 0;
}
.raw-item p {
  margin: 4px 0 0;
  color: var(--txt-2);
  white-space: pre-wrap;
}

.clean-trace {
  margin-top: 14px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--canvas);
}
.clean-trace .trace-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--txt);
  margin-bottom: 8px;
}
.clean-trace ol {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.clean-trace li {
  font-size: 12px;
  color: var(--txt-2);
  line-height: 1.5;
}

/* 上传向导 / 分段配置 */
.clean-section {
  margin-top: 16px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--canvas);
}
.clean-rule-row {
  display: flex;
  gap: 8px;
  margin-bottom: 6px;
  align-items: center;
}
.clean-rule-row .text-input { flex: 1; }
.btn-ghost {
  padding: 4px 10px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: transparent;
  color: var(--txt-3);
  cursor: pointer;
  font-size: 12px;
}
.btn-ghost:hover { color: var(--txt); border-color: var(--acc); }
.wizard-steps {
  display: flex;
  gap: 8px;
  margin: 0 0 14px;
  padding: 0;
  list-style: none;
}
.wizard-steps li {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 9px;
  color: var(--txt-3);
  font-size: 11.5px;
}
.wizard-steps li b {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.06);
  font-size: 10.5px;
}
.wizard-steps li.on {
  border-color: rgba(145, 168, 204, 0.5);
  color: var(--txt);
  background: rgba(145, 168, 204, 0.08);
}
.wizard-steps li.on b {
  background: var(--acc);
  color: #fff;
}
.wizard-steps li.done {
  color: var(--txt-2);
}
.mode-cards {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  margin: 10px 0 14px;
}
.mode-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 13px;
  text-align: left;
  border: 1px solid var(--glass-line-soft);
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.025);
  cursor: pointer;
  font-size: 11.5px;
  color: var(--txt-3);
  line-height: 1.55;
}
.mode-card strong {
  font-size: 12.5px;
  color: var(--txt);
}
.mode-card.on {
  border-color: rgba(145, 168, 204, 0.55);
  background: rgba(145, 168, 204, 0.09);
  box-shadow: 0 0 0 2px rgba(145, 168, 204, 0.12);
}
.grid-2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.ks-picks {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 14px;
  padding: 8px 10px;
  border: 1px solid var(--line, #e5e7eb);
  border-radius: 8px;
  max-height: 160px;
  overflow: auto;
}
.ks-pick {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  white-space: nowrap;
}
.text-input {
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--line, #e5e7eb);
  border-radius: 8px;
  background: var(--panel, #fff);
  color: var(--txt, #111827);
  font-size: 12.5px;
}
.field-inline,
.field-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.field-inline .label,
.field-block .label {
  color: var(--txt-2, #374151);
  font-size: 12px;
  font-weight: 600;
}
/* 知识库分类（M4-64）：分类管理抽屉（入口在知识库目录页头，表单内只做选择） */
.cat-create {
  display: flex;
  align-items: flex-end;
  gap: 10px;
}
.cat-create > :first-child {
  flex: 1 1 auto;
  min-width: 0;
}
.cat-manager {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.cat-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.cat-table th,
.cat-table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--line, #e5e7eb);
  text-align: left;
  vertical-align: middle;
}
.cat-table th {
  font-weight: 600;
  color: var(--txt-2, #374151);
  font-size: 12px;
}
.cat-table td.mono {
  font-variant-numeric: tabular-nums;
}
.cat-name-input {
  width: 100%;
  min-width: 120px;
  padding: 6px 9px;
  border: 1px solid var(--line, #e5e7eb);
  border-radius: 6px;
  background: var(--panel, #fff);
  color: var(--txt, #111827);
  font: inherit;
  font-size: 13px;
}
.cat-status {
  margin-left: 8px;
  font-style: normal;
  font-size: 12px;
  color: var(--txt-2, #6b7280);
}
.confirm {
  display: grid;
  grid-template-columns: 88px minmax(0, 1fr);
  gap: 10px;
  margin: 0 0 12px;
  padding: 12px;
  border: 1px solid var(--line, #e5e7eb);
  border-radius: 10px;
  background: var(--panel-2, #f9fafb);
  font-size: 12.5px;
}
.confirm dt {
  color: var(--txt-3, #6b7280);
}
.confirm dd {
  margin: 0;
  color: var(--txt, #111827);
  overflow-wrap: anywhere;
}

/* ---------- 分段明细 ---------- */
.chunk-section {
  margin: 14px 0 4px;
  padding-top: 12px;
  border-top: 1px dashed var(--line, #e5e7eb);
}
.chunk-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
  font-size: 13px;
}
.chunk-search {
  display: flex;
  align-items: center;
  gap: 6px;
}
.chunk-search .text-input {
  width: 200px;
}
.chunk-group {
  border: 1px solid var(--line);
  border-radius: 10px;
  padding: 8px 10px;
  margin-top: 10px;
  background: var(--panel-2);
}
.chunk-group-head {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  user-select: none;
  border-radius: 6px;
  padding: 2px 4px;
  transition: background 0.15s var(--ease);
}
.chunk-group-head:hover {
  background: var(--active);
}
.chunk-group-head:focus-visible {
  outline: 2px solid var(--focus);
  outline-offset: 2px;
}
.chunk-caret {
  width: 14px;
  color: var(--txt-3);
}
.chunk-parent-body {
  margin-top: 8px;
}
.chunk-parent-actions {
  display: flex;
  justify-content: flex-end;
  margin-top: 4px;
}
.chunk-children {
  margin: 8px 0 4px 22px;
  padding-left: 10px;
  border-left: 2px solid var(--line-hi);
}
.chunk-children .chunk-item {
  background: var(--panel);
}
.chunk-children-title {
  margin: 2px 0 4px;
  color: var(--txt-3);
  font-size: 12px;
}
.chunk-item {
  margin-bottom: 8px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--panel);
}
.chunk-item > header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  font-size: 12px;
}
.chunk-item > header .ui-btn {
  margin-left: auto;
}
.chunk-kind {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--acc-12);
  color: var(--acc);
  font-size: 11px;
}
.chunk-group-head .chunk-kind {
  background: var(--na-bg);
  color: var(--txt-2);
}
.chunk-path {
  overflow: hidden;
  max-width: 220px;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--txt-3);
}
.chunk-meta {
  color: var(--txt-3);
}
.chunk-text {
  margin: 0;
  max-height: 96px;
  overflow: auto;
  white-space: pre-wrap;
  color: var(--txt);
  font-size: 12.5px;
  line-height: 1.65;
}
.chunk-editor {
  width: 100%;
  box-sizing: border-box;
  padding: 8px 10px;
  border: 1px solid var(--line, #e5e7eb);
  border-radius: 8px;
  font-family: inherit;
  font-size: 12.5px;
  line-height: 1.6;
  resize: vertical;
}
.chunk-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 8px;
}
.chunk-actions .hint {
  margin-right: auto;
}
.chunk-pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 0;
  color: var(--txt-3, #6b7280);
  font-size: 12px;
}
.pager-btn {
  height: 28px;
  padding: 0 10px;
  margin-left: 6px;
  border: 1px solid var(--line, #e5e7eb);
  border-radius: 6px;
  background: transparent;
  color: var(--txt-2, #4b5563);
  font-size: 12px;
  cursor: pointer;
}
.pager-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
/* ---------- 知识库配置抽屉（基础信息 / 检索策略 / 成员文档） ---------- */
.ks-drawer {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.ks-tabs {
  display: flex;
  gap: 20px;
  padding: 0;
  border: 0;
  border-bottom: 1px solid var(--border-subtle);
  border-radius: 0;
  background: transparent;
}
.ks-tabs button {
  position: relative;
  flex: 0 0 auto;
  height: 34px;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  color: var(--txt-3);
  font-size: 12.5px;
  cursor: pointer;
  transition: color 0.18s ease;
}
.ks-tabs button:hover {
  color: var(--txt);
  background: transparent;
}
.ks-tabs button.on {
  color: var(--txt);
  background: transparent;
  box-shadow: none;
}
.ks-tabs button.on::after {
  content: "";
  position: absolute;
  right: 0;
  bottom: -1px;
  left: 0;
  height: 2px;
  border-radius: 2px;
  background: var(--acc);
}
.tab-count {
  display: inline-block;
  min-width: 18px;
  margin-left: 5px;
  padding: 0 5px;
  border-radius: 9px;
  background: rgba(255, 255, 255, 0.08);
  color: var(--txt-3);
  font: 10px/16px var(--font-mono);
  text-align: center;
}
.select-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.select-field > span {
  color: var(--txt-3);
  font-size: 10.5px;
  letter-spacing: 0.04em;
}
.select-field select {
  height: 34px;
  padding: 0 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: rgba(0, 0, 0, 0.24);
  color: var(--txt);
  font-size: 12.5px;
}
.select-field.grow {
  flex: 1;
}
.policy-group {
  border: 1px solid var(--line);
  border-radius: 10px;
  overflow: hidden;
}
.policy-group > header {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 9px 12px;
  background: var(--panel-2);
}
.policy-group > header strong {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--txt);
}
.policy-group > header span {
  color: var(--txt-3);
  font-size: 11.5px;
}
.policy-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px 18px;
  padding: 12px 14px;
}
.policy-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 32px;
}
.policy-label {
  color: var(--txt-2);
  font-size: 12px;
}
.number-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.number-row input {
  width: 96px;
  height: 32px;
  padding: 0 8px;
  border: 1px solid var(--line);
  border-radius: 7px;
  background: var(--panel-2);
  color: var(--txt);
  font-size: 12.5px;
}
.number-row em {
  color: var(--txt-3);
  font-size: 11px;
  font-style: normal;
}
.switch-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.switch-row input {
  width: 16px;
  height: 16px;
  accent-color: var(--acc);
}
.switch-row em {
  color: var(--txt-3);
  font-size: 11.5px;
  font-style: normal;
}
.members-tab {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.add-row {
  display: flex;
  align-items: flex-end;
  gap: 10px;
}
@media (max-width: 720px) {
  .policy-grid {
    grid-template-columns: 1fr;
  }
  .add-row {
    flex-wrap: wrap;
  }
}

/* ---------- 清洗结果回看 ---------- */
.clean-result {
  display: grid;
  grid-template-columns: 190px minmax(0, 1fr);
  gap: 10px;
  margin-top: 4px;
}
.clean-nav {
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 56vh;
  overflow: auto;
  padding-right: 8px;
  border-right: 1px solid var(--border-subtle);
}
.clean-nav button {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--txt-2);
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.clean-nav button:hover { background: rgba(255, 255, 255, 0.04); }
.clean-nav button.on { background: var(--l3, rgba(255, 255, 255, 0.08)); color: var(--txt); }
.clean-nav button span { flex: none; font-size: 11px; color: var(--txt-3); }
.clean-body { display: flex; flex-direction: column; min-width: 0; }
.clean-body-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
  font-size: 12px;
  color: var(--txt-2);
}
.clean-text {
  margin: 0;
  padding: 10px 12px;
  max-height: 56vh;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.7;
  color: var(--txt);
  background: rgba(0, 0, 0, 0.18);
  border: 1px solid var(--border-subtle);
  border-radius: 8px;
}
.clean-warn { margin: 0; font-size: 12px; color: var(--warning, #e0b06a); }
.clean-reduce { margin-left: 6px; color: var(--ok, #7acdb0); }

/* M4-58 BM25 索引诊断条 */
.index-status {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  margin: 0 0 10px;
  padding: 8px 12px;
  font-size: 12px;
  color: var(--txt-dim, #9aa4b2);
  background: rgba(0, 0, 0, 0.16);
  border: 1px solid var(--border-subtle);
  border-radius: 8px;
}
.index-status .mono { color: var(--txt); }
.index-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--warning, #e0b06a);
  box-shadow: 0 0 6px rgba(224, 176, 106, 0.6);
}
.index-dot.ok {
  background: var(--ok, #7acdb0);
  box-shadow: 0 0 6px rgba(122, 205, 176, 0.6);
}
.index-warn { color: var(--warning, #e0b06a); }
@media (max-width: 820px) {
  .clean-result { grid-template-columns: 1fr; }
  .clean-nav {
    flex-direction: row;
    flex-wrap: wrap;
    max-height: none;
    padding: 0 0 8px;
    border-right: 0;
    border-bottom: 1px solid var(--border-subtle);
  }
}

.kb-filters, .kb-nav, .kb-nav button, .kb-back, .kb-custom {
  display: flex;
  align-items: center;
  gap: 8px;
}
.kb-filters, .kb-nav { flex-wrap: wrap; margin-bottom: 16px; }
.kb-search { position: relative; width: min(100%, 288px); }
.kb-search svg { position: absolute; left: 11px; top: 9px; color: var(--txt-2); pointer-events: none; }
.kb-search input[type="search"], .kb-query textarea, .kb-query :deep(.ui-field__input) {
  width: 100%;
  padding: 10px 12px;
  font: inherit;
  font-size: 13px;
  background: var(--canvas);
  color: var(--txt);
  border: 1px solid var(--line-hi);
  border-radius: 8px;
  box-shadow: none;
}
.kb-search input[type="search"] { height: 34px; padding: 0 12px 0 34px; }
.kb-search input::placeholder, .kb-query textarea::placeholder { color: var(--txt-2); opacity: 1; }
.kb-search input[type="search"]:focus, .kb-query textarea:focus, .kb-query :deep(.ui-field__input:focus) {
  border-color: var(--acc);
  outline: none;
  box-shadow: 0 0 0 3px var(--acc-12);
}
.kb-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(270px, 100%), 1fr));
  gap: 16px;
}
.kb-item { position: relative; min-width: 0; }
.kb-card, .kb-query, .kb-results {
  min-width: 0;
  background: var(--glass-bg);
  border: 1px solid var(--glass-line);
  border-radius: 14px;
  box-shadow: var(--e1);
  color: var(--txt);
  overflow-wrap: anywhere;
}
.kb-card {
  display: grid;
  width: 100%;
  height: 100%;
  grid-template-columns: 40px minmax(0, 1fr);
  grid-template-rows: auto 1fr auto;
  gap: 4px 12px;
  padding: 18px 18px 14px;
  text-align: left;
  cursor: pointer;
  transition: border-color 150ms, box-shadow 150ms;
}
.kb-card:hover, .kb-card:focus-visible, .kb-item:has(details[open]) .kb-card {
  border-color: var(--acc);
  box-shadow: var(--e2);
}
.kb-book {
  display: grid;
  place-items: center;
  grid-row: 1 / 3;
  height: 40px;
  border-radius: 10px;
  background: var(--acc-12);
  color: var(--acc);
}
.kb-card strong, .kb-query label[for="kb-query"], .kb-results h3 {
  font-size: 15px;
  font-weight: 600;
  color: var(--txt-strong);
  line-height: 1.5;
}
.kb-category, .kb-card small { color: var(--txt-2); font-size: 12px; }
.kb-card small { grid-column: 1 / -1; margin-top: 14px; border-top: 1px solid var(--line); padding: 13px 30px 0 0; }
.kb-menu { position: absolute; bottom: 8px; right: 12px; }
.kb-menu summary { list-style: none; cursor: pointer; padding: 6px 8px; border-radius: 7px; color: var(--txt-2); }
.kb-menu button {
  position: absolute;
  right: 0;
  bottom: 100%;
  z-index: 3;
  width: max-content;
  padding: 10px 16px;
  background: var(--panel);
  border: 1px solid var(--line-hi);
  border-radius: 8px;
  color: var(--sev);
  box-shadow: var(--e2);
  cursor: pointer;
}
.kb-menu button:hover { background: var(--panel); text-decoration: underline; }
.kb-nav { border-bottom: 1px solid var(--line-hi); padding-bottom: 10px; }
.kb-nav button, .kb-back {
  background: transparent;
  border: 0;
  border-radius: 8px;
  color: var(--txt-2);
  padding: 9px 12px;
  cursor: pointer;
  font: inherit;
  font-size: 13px;
}
.kb-back { margin-bottom: 6px; padding: 2px 0; gap: 3px; }
.kb-back:hover { color: var(--acc); }
.kb-settings { margin-left: auto; }
.kb-nav button:hover, .kb-menu summary:hover, .kb-menu[open] summary { background: var(--raised); color: var(--txt); }
.kb-nav button[aria-pressed=true], .kb-query .ks-chip:has(:checked) {
  background: var(--acc-12);
  color: var(--acc);
  font-weight: 600;
}
.kb-work, .kb-content { min-width: 0; }
.kb-test { display: grid; grid-template-columns: minmax(320px, 2fr) minmax(0, 3fr); gap: 18px; align-items: start; }
.kb-query, .kb-results { padding: clamp(16px, 1.6vw, 24px); font-size: 13px; }
.kb-query { display: grid; align-content: start; gap: 16px; }
.kb-query textarea { resize: vertical; line-height: 1.65; min-height: 128px; }
.kb-query input { accent-color: var(--acc); }
.kb-custom, .kb-query .ks-chip { cursor: pointer; }
.kb-query .ks-chip { padding: 5px 10px; font-size: 12px; }
.kb-weight { display: grid; gap: 8px; }
.kb-weight small, .kb-query .ks-label, .kb-query :deep(.ui-field__label) { font-size: 12px; color: var(--txt-2); }
.kb-results { display: flex; flex-direction: column; gap: 12px; line-height: 1.6; }
.kb-results h3 { margin: 0; }
.kb-results > .hint { margin: 0; font-size: 13px; color: var(--txt-2); }
.knowledge.is-recall { overflow-y: auto; }
.knowledge.is-recall .page-head { margin-bottom: 0; }
.is-recall .kb-nav { margin-bottom: 12px; padding-bottom: 0; }
@media (min-width: 1051px) {
  .is-recall .page-head > div:first-child { display: flex; align-items: center; gap: 14px; }
  .is-recall .kb-back { margin: 0; flex: none; }
  .is-recall .page-title { font-size: 22px; overflow-wrap: anywhere; }
}
@media (min-width: 1051px) and (min-height: 650px) {
  .knowledge.is-recall { padding-bottom: 20px; }
  .is-recall .kb-work { display: flex; flex-direction: column; flex: 1; min-height: 0; }
  .is-recall .kb-content { flex: 1; min-height: 0; }
  .kb-test { height: 100%; grid-template-rows: minmax(0, 1fr); }
  .kb-query, .kb-results { max-height: 100%; overflow-y: auto; scrollbar-width: thin; }
  .kb-results { height: 100%; }
  .kb-results > * { flex: none; }
}
.kb-empty { flex: 1; display: grid; place-items: center; align-content: center; min-height: 160px; gap: 12px; text-align: center; color: var(--txt-2); }
.kb-empty svg { color: var(--acc); }
@media (max-width: 1050px) {
  .kb-test { grid-template-columns: minmax(0, 1fr); }
  .kb-settings { margin-left: 0; }
}
@media (max-width: 640px) {
  .kb-search { width: 100%; }
  .kb-nav { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .kb-nav button { padding: 8px 4px; }
}
.upload-preview { display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:20px }
.preview-pane { align-self:start;position:sticky;top:0;max-height:70vh;overflow:auto;background:var(--panel);border:1px solid var(--line-hi);border-radius:12px;padding:16px }
.preview-pane p { white-space:pre-wrap;overflow-wrap:anywhere }
.preview-pane article { border-top:1px solid var(--line);padding:12px 0 }
@media(max-width:760px){.upload-preview{grid-template-columns:1fr}.preview-pane{position:static}}
</style>
