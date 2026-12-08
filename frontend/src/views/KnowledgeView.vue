<script setup lang="ts">
/* M3-04 知识库工作台：文档管道状态 / 上传与重试 / 三类失效之一的下架 /
 * Wiki 同步源（新建·编辑·启停·同步）/ 已复核案例入库。
 * 后端：core/api/v1/knowledge.py + core/modules/knowledge/service.py */
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { ApiClientError, snakeToCamel } from '@/api/client'
import { useToastStore } from '@/stores/toast'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseCheckList from '@/components/ui/BaseCheckList.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import {
  DOC_STATUS_LABELS,
  DOC_TYPE_LABELS,
  KNOWLEDGE_GRADE_LABELS,
  KNOWLEDGE_GRADE_OPTIONS,
  KNOWLEDGE_STATUS_LABELS,
  labelOf,
} from '@/utils/labels'
import {
  addKnowledgeSetMember,
  createKnowledgeSet,
  createWikiSource,
  deleteKnowledgeSet,
  deprecateKnowledgeDocument,
  downloadKnowledgeAttachment,
  fetchChunkOptions,
  fetchCleanStrategies,
  fetchCredentials,
  fetchDocumentChunkConfig,
  fetchDocumentChunkGroups,
  fetchKnowledgeDocuments,
  fetchKnowledgeSetMembers,
  fetchKnowledgeSetPolicyFields,
  fetchKnowledgeSets,
  fetchWikiSources,
  ingestReviewCase,
  fetchReviewCases,
  removeKnowledgeSetMember,
  republishKnowledgeDocument,
  reprocessKnowledgeDocument,
  searchKnowledge,
  setWikiSourceStatus,
  syncWikiSource,
  updateDocumentChunkConfig,
  updateKnowledgeChunk,
  updateKnowledgeSet,
  updateWikiSource,
  uploadKnowledgeDocument,
} from '@/api/endpoints'
import type {
  ChunkConfigDetailDto,
  ChunkConfigDto,
  ChunkOptionsDto,
  CleanStrategyDto,
  CredentialDto,
  KnowledgeChunkDto,
  KnowledgeChunkGroupDto,
  KnowledgeDocumentRowDto,
  KnowledgeSearchResultDto,
  KnowledgeSetDto,
  KnowledgeSetMemberDto,
  KnowledgeSetPolicyFieldDto,
  ReviewCaseDto,
  WikiSourceDto,
} from '@/api/types'

const toast = useToastStore()

const docs = ref<KnowledgeDocumentRowDto[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const loading = ref(false)
const error = ref('')
const statusFilter = ref('')
const actingId = ref<number | null>(null)

const sets = ref<KnowledgeSetDto[]>([])
const activeKsId = ref<number | null>(null)
const sources = ref<WikiSourceDto[]>([])
const sourceError = ref('')
const syncingId = ref<number | null>(null)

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

async function loadSources(): Promise<void> {
  sourceError.value = ''
  try {
    const res = await fetchWikiSources(1, 50)
    sources.value = res.items
  } catch (e) {
    sourceError.value = message(e, 'Wiki 同步源加载失败')
  }
}

async function loadSets(): Promise<void> {
  try {
    sets.value = await fetchKnowledgeSets()
    if (activeKsId.value && !sets.value.some((s) => Number(s.ksId) === activeKsId.value)) {
      activeKsId.value = null
    }
    if (!searchKsIds.value.length) searchKsIds.value = sets.value.map((s) => s.ksId)
  } catch {
    sets.value = []
  }
}

/* 凭据下拉：Wiki 同步源的 Bearer 凭据（只列元信息，不含密文） */
const creds = ref<CredentialDto[]>([])
async function loadCreds(): Promise<void> {
  try {
    const res = await fetchCredentials({ page: 1, pageSize: 100 })
    creds.value = res.items
  } catch {
    creds.value = []
  }
}

/** 知识库多选项（新建/编辑同步源、案例入库共用） */
const ksOptions = computed(() =>
  sets.value.map((s) => ({
    id: Number(s.ksId),
    label: s.name,
    hint: [
      labelOf(KNOWLEDGE_GRADE_LABELS, s.grade),
      s.category || '未分类',
      `${s.memberCount ?? 0} 篇`,
    ].join(' · '),
    disabled: s.status !== 'ACTIVE',
  })),
)

/* ---------- 知识库目录（knowledge_set：分类/分级 + 检索策略 + 成员挂载） ----------
 * 知识集已并入本页：一个知识库 = 一类资料目录，检索策略按库生效，成员是该库挂载的文档版本；
 * 授权仍按整库在「服务授权」勾选。 */
type KsTab = 'basic' | 'policy' | 'members'
const ksOpen = ref(false)
const ksTab = ref<KsTab>('basic')
const ksEditing = ref<KnowledgeSetDto | null>(null)
const ksSaving = ref(false)
const ksError = ref('')
const ksForm = reactive({
  name: '',
  category: '',
  grade: 'INTERNAL',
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
  activeKsId.value = id
  page.value = 1
  if (id) uploadKs.value = String(id)
  void loadDocs()
}

async function openKsCreate(): Promise<void> {
  ksEditing.value = null
  ksTab.value = 'basic'
  Object.assign(ksForm, { name: '', category: '', grade: 'INTERNAL', status: 'ACTIVE' })
  ksError.value = ''
  await ensureKsPolicyFields()
  initKsPolicy()
  ksOpen.value = true
}

async function openKsEdit(s: KnowledgeSetDto): Promise<void> {
  ksEditing.value = s
  ksTab.value = 'basic'
  Object.assign(ksForm, {
    name: s.name,
    category: s.category ?? '',
    grade: s.grade ?? 'INTERNAL',
    status: s.status === 'DISABLED' ? 'DISABLED' : 'ACTIVE',
  })
  ksError.value = ''
  await ensureKsPolicyFields()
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
        category: ksForm.category.trim() || null,
        grade: ksForm.grade,
        retrieverConfig: { ...ksPolicy },
        status: ksForm.status,
        expectedRevision: ksEditing.value.revision,
      })
      toast.success(`知识库「${name}」已更新`)
    } else {
      const created = await createKnowledgeSet({
        name,
        category: ksForm.category.trim() || null,
        grade: ksForm.grade,
        retrieverConfig: { ...ksPolicy },
      })
      toast.success(`知识库「${created.name}」已创建，并已为你授予整库访问权限`)
      activeKsId.value = created.ksId
      uploadKs.value = String(created.ksId)
    }
    ksOpen.value = false
    await loadSets()
    await loadDocs()
  } catch (e) {
    ksError.value = message(e, '保存失败')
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
  if (!window.confirm(`从知识库移除「${row.title}」？仅解除归属，不下架文档、不删向量。`)) return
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

function ksRefText(s: KnowledgeSetDto): string {
  const parts: string[] = []
  if (s.assistantRefCount) parts.push(`智能体引用 ${s.assistantRefCount}`)
  if (s.wikiRefCount) parts.push(`Wiki 同步源 ${s.wikiRefCount}`)
  return parts.length ? parts.join(' · ') : '未被引用'
}

function ksPolicySummary(s: KnowledgeSetDto): string {
  const cfg = s.retrieverConfig as Record<string, unknown> | undefined
  const v = policyRawValue(cfg, 'vector_top_k') ?? '—'
  const k = policyRawValue(cfg, 'keyword_top_k') ?? '—'
  return `向量 ${v} / 关键词 ${k} · ${policyRawValue(cfg, 'rerank_enabled') ? '重排开' : '重排关'}`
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
    if (reason === 'referenced_by_wiki_source') {
      return '该知识库仍被 Wiki 同步源引用，请先调整或删除对应同步源'
    }
    return e.message || '删除失败'
  }
  return message(e, '删除失败')
}

async function removeKs(s: KnowledgeSetDto): Promise<void> {
  const name = s.name
  if (!window.confirm(`确认删除知识库「${name}」？\n\n知识库内仍有已启用文档、被智能体或同步源引用时会被拒绝。`)) {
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
  await Promise.all([loadDocs(), loadSources(), loadSets(), loadCreds()])
}
onMounted(loadAll)

const columns: TableColumn[] = [
  { key: 'title', title: '标题' },
  { key: 'docType', title: '类型', width: '80px' },
  { key: 'ksIds', title: '知识库', width: '180px' },
  { key: 'versionStatus', title: '状态', width: '110px' },
  { key: 'errorSummary', title: '最近错误', width: '240px' },
  { key: 'publishedAt', title: '发布时间', width: '170px', mono: true },
  { key: 'actions', title: '操作', width: '260px' },
]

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
    return picked ? `自定义策略：${picked.name}` : '自定义策略（未选择）'
  }
  const s = cleanStrategies.value.find((x) => x.value === cleanStrategy.value)
  return s?.label ?? '标准清洗（推荐）'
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
  uploadKs.value = activeKsId.value
    ? String(activeKsId.value)
    : (sets.value[0] ? String(sets.value[0].ksId) : '')
  uploadError.value = ''
  void loadChunkOptions()
  void loadCleanLibrary()
}

function nextUploadStep(): void {
  uploadError.value = ''
  if (uploadStep.value === 1) {
    if (chunkForm.chunkSize < 32 || chunkForm.chunkSize > 4096) {
      uploadError.value = '每段字数需在 32 ~ 4096 之间'
      return
    }
    if (chunkForm.overlap < 0 || chunkForm.overlap > Math.floor(chunkForm.chunkSize / 2)) {
      uploadError.value = `重叠字数不能超过每段字数的一半（≤ ${Math.floor(chunkForm.chunkSize / 2)}）`
      return
    }
    if (cleanStrategy.value === 'STRATEGY' && !cleanStrategyId.value) {
      uploadError.value = '请选择一个自定义清洗策略，或切换回内置清洗口径'
      return
    }
    onCustomSeparator()
  }
  if (uploadStep.value === 2 && !uploadFile.value) {
    uploadError.value = '请选择文件'
    return
  }
  uploadStep.value = Math.min(3, uploadStep.value + 1)
}

function prevUploadStep(): void {
  uploadError.value = ''
  uploadStep.value = Math.max(1, uploadStep.value - 1)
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
      cleanConfig: cleanStrategy.value === 'STRATEGY'
        ? { strategy: 'STRATEGY', strategyId: cleanStrategyId.value }
        : {
            strategy: cleanStrategy.value,
            customRules: customCleanRules.value.filter((r) => r.pattern),
            excludePatterns: excludePatterns.value.split(/[,，]+/).map((s) => s.trim()).filter(Boolean),
          },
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
  if (!window.confirm(`确认下架「${row.title}」？下架后立即不可检索（向量异步清理）。`)) return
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
  if (!window.confirm(`确认重新上架「${row.title}」？\n\n将复用原件重新解析、索引，完成后自动变为启用。`)) return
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
  return ['FAILED', 'MANUAL_REVIEW', 'INDEXING'].includes(row.versionStatus)
}

/* ---------- Wiki 源 ---------- */
const sourceOpen = ref(false)
const sourceEditing = ref<WikiSourceDto | null>(null)
const sourceBusy = ref(false)
const sourceFormError = ref('')
const sourceForm = reactive({
  name: '',
  baseUrl: '',
  spaceKey: '',
  ksIds: [] as number[],
  credentialRef: null as number | null,
})

function openSourceCreate(): void {
  sourceEditing.value = null
  sourceForm.name = ''
  sourceForm.baseUrl = ''
  sourceForm.spaceKey = ''
  sourceForm.ksIds = sets.value[0] ? [Number(sets.value[0].ksId)] : []
  sourceForm.credentialRef = null
  sourceFormError.value = ''
  sourceOpen.value = true
}

function openSourceEdit(row: WikiSourceDto): void {
  sourceEditing.value = row
  sourceForm.name = row.name
  sourceForm.baseUrl = row.baseUrl
  sourceForm.spaceKey = row.spaceKey
  sourceForm.ksIds = row.knowledgeSetIds.map((id) => Number(id))
  sourceForm.credentialRef = row.credentialRef == null ? null : Number(row.credentialRef)
  sourceFormError.value = ''
  sourceOpen.value = true
}

async function saveSource(): Promise<void> {
  sourceFormError.value = ''
  const common = {
    name: sourceForm.name.trim(),
    baseUrl: sourceForm.baseUrl.trim(),
    spaceKey: sourceForm.spaceKey.trim(),
    knowledgeSetIds: [...sourceForm.ksIds],
  }
  if (!common.name || !common.baseUrl || !common.spaceKey) {
    sourceFormError.value = '名称 / 地址 / 空间标识均为必填'
    return
  }
  if (!common.knowledgeSetIds.length) {
    sourceFormError.value = '请至少选择一个目标知识库'
    return
  }
  sourceBusy.value = true
  try {
    if (sourceEditing.value) {
      await updateWikiSource(sourceEditing.value.sourceId, {
        ...common,
        credentialRef: sourceForm.credentialRef,
        expectedRevision: sourceEditing.value.revision,
      })
      toast.success('Wiki 源已更新')
    } else {
      await createWikiSource({
        ...common,
        credentialRef: sourceForm.credentialRef,
      })
      toast.success('Wiki 源已创建（保存前已做出站校验）')
    }
    sourceOpen.value = false
    await loadSources()
  } catch (e) {
    sourceFormError.value = message(e, '保存失败')
  } finally {
    sourceBusy.value = false
  }
}

async function toggleSource(row: WikiSourceDto): Promise<void> {
  try {
    const next = row.status === 'ACTIVE' ? 'DISABLED' : 'ACTIVE'
    await setWikiSourceStatus(row.sourceId, next, row.revision)
    toast.success(`同步源已${next === 'ACTIVE' ? '启用' : '停用'}`)
    await loadSources()
  } catch (e) {
    sourceError.value = message(e, '启停失败')
  }
}

async function runSync(row: WikiSourceDto): Promise<void> {
  syncingId.value = row.sourceId
  try {
    const out = await syncWikiSource(row.sourceId)
    toast.success(
      `同步完成：新增 ${out.created} / 更新 ${out.updated} / 未变 ${out.unchanged} / ` +
      `下架 ${out.deprecated}（水位${out.advanced ? '已推进' : '未变'}）`)
    await Promise.all([loadSources(), loadDocs()])
  } catch (e) {
    sourceError.value = message(e, '同步失败')
    await loadSources()
  } finally {
    syncingId.value = null
  }
}

function cursorText(row: WikiSourceDto): string {
  const at = row.cursorJson['last_updated_at']
  return typeof at === 'string' && at ? at.replace('T', ' ').slice(0, 19) : '—'
}

/* ---------- 案例入库 ---------- */
const caseOpen = ref(false)
const caseReviewId = ref<number | null>(null)
const caseKs = ref<number[]>([])
const caseBusy = ref(false)
const caseError = ref('')
const caseResult = ref('')
const reviewCases = ref<ReviewCaseDto[]>([])
const reviewCasesLoading = ref(false)

async function loadReviewCases(): Promise<void> {
  reviewCasesLoading.value = true
  try {
    const res = await fetchReviewCases({ pageSize: 100 })
    reviewCases.value = res.items
  } catch {
    reviewCases.value = []
  } finally {
    reviewCasesLoading.value = false
  }
}

function reviewCaseLabel(r: ReviewCaseDto): string {
  const who = r.title || r.bizNo || `事件 #${r.incidentId}`
  return `#${r.reviewId} · ${who}`
}

function openCase(): void {
  caseReviewId.value = null
  caseKs.value = sets.value[0] ? [Number(sets.value[0].ksId)] : []
  caseError.value = ''
  caseResult.value = ''
  reviewCases.value = []
  caseOpen.value = true
  void loadReviewCases()
}

async function doIngest(): Promise<void> {
  caseError.value = ''
  caseResult.value = ''
  const reviewId = caseReviewId.value
  if (!reviewId || !Number.isInteger(reviewId) || reviewId <= 0) {
    caseError.value = '请选择要入库的已复核案例'
    return
  }
  if (!caseKs.value.length) {
    caseError.value = '请至少选择一个目标知识库'
    return
  }
  caseBusy.value = true
  try {
    const out = await ingestReviewCase(reviewId, [...caseKs.value])
    caseResult.value =
      `已入库：文档 #${out.docId} / 版本 #${out.docVersionId}（${out.status}）` +
      `\n外部键：${out.externalRef}`
    await loadDocs()
  } catch (e) {
    caseError.value = message(e, '案例入库失败')
  } finally {
    caseBusy.value = false
  }
}

/* ---------- 检索测试 / 附件下载 ---------- */
const searchQuery = ref('')
const searchTopK = ref('8')
const searchKsIds = ref<number[]>([])
const searchBusy = ref(false)
const searchError = ref('')
const searchResult = ref<KnowledgeSearchResultDto | null>(null)
const downloadingId = ref<number | null>(null)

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
      topK,
    })
  } catch (e) {
    searchError.value = message(e, '检索失败')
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
  <div class="page knowledge">
    <header class="page-head">
      <div>
        <p class="page-kicker">知识 · KNOWLEDGE</p>
        <h1 class="page-title">知识库配置</h1>
        <p class="page-desc">
          按资料类型建库（如「运维手册」「故障案例」「制度规范」），文档上传时归入对应知识库；
          每个库可单独配置检索策略、挂载成员文档，检索测试与服务授权都以整个知识库为单位。
        </p>
      </div>
      <div class="head-actions">
        <BaseButton @click="openUpload">上传文档</BaseButton>
        <BaseButton @click="openCase">案例入库</BaseButton>
        <BaseButton type="primary" @click="openKsCreate">新建知识库</BaseButton>
      </div>
    </header>

    <!-- 知识库目录：一类资料一个库；上传归库，检索/授权按整库 -->
    <section class="panel libs">
      <header class="panel-head">
        <div>
          <h2 class="panel-title">知识库目录</h2>
          <p class="panel-desc">点击卡片切换到该库的文档；编辑或删除在卡片右上角。</p>
        </div>
        <span class="panel-meta mono">{{ sets.length }} 个库</span>
      </header>
      <div class="ks-grid">
        <button
          type="button"
          class="ks-card"
          :class="{ on: activeKsId === null }"
          @click="selectKs(null)"
        >
          <span class="ks-name">全部文档</span>
          <span class="ks-meta">不按知识库筛选</span>
          <span class="ks-count mono">{{ total }} 篇</span>
        </button>
        <button
          v-for="s in sets"
          :key="s.ksId"
          type="button"
          class="ks-card"
          :class="{ on: activeKsId === Number(s.ksId) }"
          @click="selectKs(Number(s.ksId))"
        >
          <span class="ks-name">{{ s.name }}</span>
          <span class="ks-meta">
            {{ s.category || '未分类' }} · {{ labelOf(KNOWLEDGE_GRADE_LABELS, s.grade || 'INTERNAL') }}
          </span>
          <span class="ks-count mono">{{ s.documentCount ?? s.memberCount ?? 0 }} 篇</span>
          <span class="ks-actions">
            <span class="ks-act" role="button" tabindex="0" @click.stop="openKsMembers(s)" @keydown.enter.stop="openKsMembers(s)">成员</span>
            <span class="ks-act" role="button" tabindex="0" @click.stop="openKsEdit(s)" @keydown.enter.stop="openKsEdit(s)">编辑</span>
            <span class="ks-act danger" role="button" tabindex="0" @click.stop="removeKs(s)" @keydown.enter.stop="removeKs(s)">删除</span>
          </span>
        </button>
      </div>
      <EmptyState v-if="!sets.length" text="还没有知识库：先新建一个，例如「运维手册」" />
    </section>

    <section class="panel docs">
      <header class="panel-head">
        <div>
          <h2 class="panel-title">文档</h2>
          <p class="panel-desc">
            {{ activeKsId === null ? '全部知识库的文档版本' : `当前：${ksName(activeKsId)}` }}
          </p>
        </div>
        <div class="doc-filters">
          <select v-model="statusFilter" class="filter-select" aria-label="文档状态筛选">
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
          <button class="ghost-action" type="button" @click="page = 1; loadDocs()">查询</button>
        </div>
      </header>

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
        <template #cell-errorSummary="{ value }">
          <span class="err-cell" :title="String(value ?? '')">{{ value || '—' }}</span>
        </template>
        <template #cell-publishedAt="{ value }">
          <span class="mono">{{ fmt(value as string | null) }}</span>
        </template>
        <template #cell-actions="{ row }">
          <div class="row-actions">
            <BaseButton @click="openChunkConfig(row as KnowledgeDocumentRowDto)">分段</BaseButton>
            <BaseButton
              :loading="downloadingId === (row as KnowledgeDocumentRowDto).docVersionId"
              @click="downloadAttachment((row as KnowledgeDocumentRowDto).docVersionId, (row as KnowledgeDocumentRowDto).title)"
            >
              原件
            </BaseButton>
            <BaseButton
              v-if="canRetry(row as KnowledgeDocumentRowDto)"
              :loading="actingId === (row as KnowledgeDocumentRowDto).docVersionId"
              @click="reprocess(row as KnowledgeDocumentRowDto)"
            >
              重试
            </BaseButton>
            <BaseButton
              v-if="(row as KnowledgeDocumentRowDto).docStatus === 'ACTIVE'"
              :loading="actingId === (row as KnowledgeDocumentRowDto).docVersionId"
              @click="deprecate(row as KnowledgeDocumentRowDto)"
            >
              下架
            </BaseButton>
            <BaseButton
              v-if="(row as KnowledgeDocumentRowDto).versionStatus === 'DEPRECATED'"
              :loading="actingId === (row as KnowledgeDocumentRowDto).docVersionId"
              @click="republish(row as KnowledgeDocumentRowDto)"
            >
              重新上架
            </BaseButton>
          </div>
        </template>
        <template #empty>
          <EmptyState text="暂无知识文档，先上传或配置 Wiki 同步源" />
        </template>
      </BaseTable>

      <footer class="doc-pager">
        <span class="mono doc-total">共 {{ total }} 条 · 第 {{ page }} 页</span>
        <div class="doc-pager-btns">
          <button class="pager-btn" type="button" :disabled="page <= 1" @click="page -= 1; loadDocs()">上一页</button>
          <button class="pager-btn" type="button" :disabled="page * pageSize >= total" @click="page += 1; loadDocs()">下一页</button>
        </div>
      </footer>
    </section>

    <!-- 检索测试 -->
    <section class="card">
      <header class="card-head">
        <div>
          <h3 class="card-title">检索测试</h3>
          <p class="hint">
            通道：精确匹配 / 关键词 / 向量（Milvus），RRF 融合后按父段恢复；结果只来自所选知识集的
            ACTIVE 成员版本，越权内容不会出现。向量通道不可用时在“降级”中标注。
          </p>
        </div>
        <BaseButton type="primary" :loading="searchBusy" @click="runSearch">检索</BaseButton>
      </header>
      <div class="search-bar">
        <BaseInput v-model="searchQuery" label="检索词" placeholder="例如：数据库连接数过高" />
        <BaseInput v-model="searchTopK" label="Top K" placeholder="8" />
      </div>
      <div class="ks-picker">
        <span class="ks-label">知识集</span>
        <label v-for="s in sets" :key="s.ksId" class="ks-chip">
          <input
            type="checkbox"
            :checked="searchKsIds.includes(s.ksId)"
            @change="toggleSearchKs(s.ksId)"
          />
          {{ s.name }}
        </label>
        <span v-if="!sets.length" class="hint">暂无可用知识集</span>
      </div>
      <p v-if="searchError" class="err" role="alert">{{ searchError }}</p>
      <template v-if="searchResult">
        <p class="hint">
          命中 {{ searchResult.total }} 条 · 引用 {{ searchResult.citations.length }} 条
          <span v-if="searchResult.degraded.length"> · 降级通道：{{ searchResult.degraded.join(', ') }}</span>
        </p>
        <div v-if="searchResult.citations.length" class="cite-list">
          <article v-for="(c, i) in searchResult.citations" :key="c.chunkId" class="cite">
            <div class="cite-head">
              <b>[{{ i + 1 }}] {{ c.docName }}</b>
              <span class="mono">v{{ c.version }} · {{ c.sectionPath || '—' }} · chunk #{{ c.chunkSeq }}</span>
              <BaseButton
                :loading="downloadingId === c.documentVersionId"
                @click="downloadAttachment(c.documentVersionId, c.docName)"
              >
                下载原文
              </BaseButton>
            </div>
            <p class="cite-body">{{ c.snippet }}</p>
          </article>
        </div>
        <EmptyState v-else text="没有命中内容（可换关键词或检查知识集成员）" />
        <details v-if="searchResult.items.length" class="raw-items">
          <summary>原始命中片段（{{ searchResult.items.length }}）</summary>
          <div v-for="it in searchResult.items" :key="it.chunkId" class="raw-item">
            <span class="mono">#{{ it.chunkId }} · RRF {{ it.rrfScore }} · {{ it.channels.join('/') }}</span>
            <p>{{ it.content }}</p>
          </div>
        </details>
      </template>
    </section>

    <!-- Wiki 同步源 -->
    <section class="card">
      <header class="card-head">
        <div>
          <h3 class="card-title">Wiki 同步源</h3>
          <p class="hint">
            把 Confluence/Wiki 空间里的页面增量同步到指定知识库：按 (更新时间, page_id) 断点续拉，
            同一页面只保留最新版本，内容未变不升版本；上游删除（trashed）的页面按 WIKI_DELETED 下架。
          </p>
        </div>
        <BaseButton type="primary" @click="openSourceCreate">新建同步源</BaseButton>
      </header>
      <ErrorState v-if="sourceError" :text="sourceError" @retry="loadSources" />
      <BaseTable v-else :columns="sourceColumns" :rows="sources" row-key="sourceId">
        <template #cell-status="{ value }">
          <StatusTag :tone="tone(String(value))" :text="labelOf(KNOWLEDGE_STATUS_LABELS, value)" />
        </template>
        <template #cell-cursor="{ row }">
          <span class="mono">{{ cursorText(row as WikiSourceDto) }}</span>
        </template>
        <template #cell-lastSyncAt="{ row }">
          <span class="mono">{{ fmt((row as WikiSourceDto).lastSyncAt) }}</span>
        </template>
        <template #cell-knowledgeSetIds="{ row }">
          <span>{{ ksNames((row as WikiSourceDto).knowledgeSetIds) }}</span>
        </template>
        <template #cell-lastError="{ value }">
          <span class="err-cell" :title="String(value ?? '')">{{ value || '—' }}</span>
        </template>
        <template #cell-actions="{ row }">
          <div class="row-actions">
            <BaseButton
              :loading="syncingId === (row as WikiSourceDto).sourceId"
              @click="runSync(row as WikiSourceDto)"
            >
              同步
            </BaseButton>
            <BaseButton @click="openSourceEdit(row as WikiSourceDto)">编辑</BaseButton>
            <BaseButton @click="toggleSource(row as WikiSourceDto)">
              {{ (row as WikiSourceDto).status === 'ACTIVE' ? '停用' : '启用' }}
            </BaseButton>
          </div>
        </template>
        <template #empty>
          <EmptyState text="尚未配置 Wiki 同步源" />
        </template>
      </BaseTable>
    </section>

    <!-- 新建 / 编辑知识库：基础信息 · 检索策略 · 成员文档（知识集能力已并入） -->
    <BaseDrawer
      v-model:open="ksOpen"
      :title="ksEditing ? `知识库配置 · ${ksEditing.name}` : '新建知识库'"
      :width="840"
    >
      <div class="ks-drawer">
        <nav class="ks-tabs" role="tablist">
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
          <BaseInput v-model="ksForm.name" label="知识库名称" placeholder="如：运维手册" />
          <BaseInput
            v-model="ksForm.category"
            label="分类（可选）"
            placeholder="如：运维手册 / 故障案例 / 制度规范"
          />
          <label class="field-inline">
            <span class="label">分级</span>
            <select v-model="ksForm.grade">
              <option v-for="g in KNOWLEDGE_GRADE_OPTIONS" :key="g.value" :value="g.value">
                {{ g.label }}
              </option>
            </select>
          </label>
          <label v-if="ksEditing" class="field-inline">
            <span class="label">状态</span>
            <select v-model="ksForm.status">
              <option value="ACTIVE">启用</option>
              <option value="DISABLED">停用（被智能体引用时不允许）</option>
            </select>
          </label>
          <p v-if="ksEditing" class="hint">
            引用情况：{{ ksRefText(ksEditing) }}；当前策略：{{ ksPolicySummary(ksEditing) }}。
          </p>
          <p class="hint">
            分级只用于标注与筛选；谁能在检索/问答时使用哪个知识库，到「服务授权」按整库勾选。
            新建后创建者会自动获得该库的数据授权。
          </p>
          <p v-if="ksError" class="err" role="alert">{{ ksError }}</p>
        </section>

        <section v-else-if="ksTab === 'policy'" class="form">
          <p class="hint">
            检索策略按知识库整体生效：问答、检索测试和 Wiki 同步入库都使用这里的召回与重排参数；
            字段来自后端策略目录，保存时只提交白名单内的键。
          </p>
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

        <section v-else class="members-tab">
          <p class="hint">
            挂载只决定“哪些文档版本属于这个知识库”；检索、问答与服务授权都按整库生效。
            移除只解除归属，文档、分段和向量都不变。
          </p>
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

    <!-- 上传（三步向导：分段模式 → 文件 → 确认） -->
    <BaseDrawer v-model:open="uploadOpen" title="上传知识文档" :width="620">
      <div class="form">
        <ol class="wizard-steps">
          <li :class="{ on: uploadStep === 1, done: uploadStep > 1 }"><b>1</b>分段模式</li>
          <li :class="{ on: uploadStep === 2, done: uploadStep > 2 }"><b>2</b>选择文件</li>
          <li :class="{ on: uploadStep === 3 }"><b>3</b>确认上传</li>
        </ol>

        <template v-if="uploadStep === 1">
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
                步骤：{{ usableCleanLibrary.find((s) => s.cleanStrategyId === cleanStrategyId)?.stepSummary ?? '未选择' }}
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
        </template>

        <template v-else-if="uploadStep === 2">
          <label class="field-inline">
            <span class="label">文件（md / pdf / docx / xlsx / html / 图片）</span>
            <input type="file" accept=".md,.pdf,.docx,.xlsx,.html,.htm,.png,.jpg,.jpeg,.bmp,.tiff,.webp" @change="pickFile" />
          </label>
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
              {{ chunkDetail.chunkConfig.mode === 'PARENT_CHILD' ? '父子分段' : '通用分段' }}
              · 每段 ≤ {{ chunkDetail.chunkConfig.chunkSize }} 字
            </dd>
          </dl>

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

    <!-- 新建 / 编辑同步源 -->
    <BaseDrawer
      v-model:open="sourceOpen"
      :title="sourceEditing ? `编辑同步源 · ${sourceEditing.name}` : '新建 Wiki 同步源'"
      :width="620"
    >
      <div class="form">
        <BaseInput v-model="sourceForm.name" label="名称" placeholder="运维知识库" />
        <BaseInput
          v-model="sourceForm.baseUrl"
          label="Base URL"
          placeholder="https://wiki.example.com"
        />
        <BaseInput v-model="sourceForm.spaceKey" label="空间标识 spaceKey" placeholder="OPS" />
        <div class="field-block">
          <span class="label">目标知识库（可多选）</span>
          <BaseCheckList
            v-model="sourceForm.ksIds"
            :options="ksOptions"
            empty-text="还没有知识库，请先在「知识库目录」新建"
          />
        </div>
        <label class="field-inline">
          <span class="label">凭据（可选，Bearer 注入）</span>
          <select v-model="sourceForm.credentialRef" class="text-input">
            <option :value="null">匿名访问（不用凭据）</option>
            <option
              v-if="sourceForm.credentialRef && !creds.some((c) => c.credentialId === sourceForm.credentialRef)"
              :value="sourceForm.credentialRef"
            >
              已配置：#{{ sourceForm.credentialRef }}
            </option>
            <option v-for="c in creds" :key="c.credentialId" :value="c.credentialId">
              {{ c.name }}（{{ c.refKey }}）
            </option>
          </select>
        </label>
        <p class="hint">
          凭据在「密钥库」中创建后可在这里直接选择；匿名访问只适用于无鉴权的 Wiki。
        </p>
        <p class="hint">
          保存与每次同步都会经 EgressGuard 校验：回环/私网默认拒绝，需在
          OPS_EGRESS_PRIVATE_ALLOW 的 WIKI 项显式放行网段。
        </p>
        <p v-if="sourceFormError" class="err" role="alert">{{ sourceFormError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="sourceOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="sourceBusy" @click="saveSource">保存</BaseButton>
      </template>
    </BaseDrawer>

    <!-- 案例入库 -->
    <BaseDrawer v-model:open="caseOpen" title="已复核案例入库" :width="560">
      <div class="form">
        <label class="field-inline">
          <span class="label">已复核案例</span>
          <select v-model="caseReviewId" class="text-input">
            <option :value="null">
              {{ reviewCasesLoading ? '加载中…' : '请选择复核记录' }}
            </option>
            <option v-for="r in reviewCases" :key="r.reviewId" :value="r.reviewId">
              {{ reviewCaseLabel(r) }}
            </option>
          </select>
        </label>
        <p v-if="!reviewCasesLoading && !reviewCases.length" class="hint">
          暂无可入库的复核记录：请先在「事件处置」里对事件提交复核，复核完成后这里会出现。
        </p>
        <div class="field-block">
          <span class="label">目标知识库（可多选）</span>
          <BaseCheckList
            v-model="caseKs"
            :options="ksOptions"
            empty-text="还没有知识库，请先在「知识库目录」新建"
          />
        </div>
        <p class="hint">
          写入 doc_type=CASE / source=CASE_REVIEW，外部键 review:{id}：同一复核重复提交不升版本。
        </p>
        <pre v-if="caseResult" class="result">{{ caseResult }}</pre>
        <p v-if="caseError" class="err" role="alert">{{ caseError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="caseOpen = false">关闭</BaseButton>
        <BaseButton type="primary" :loading="caseBusy" @click="doIngest">入库</BaseButton>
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
.panel {
  padding: 16px 18px;
  border-radius: 16px;
  border: 1px solid var(--line-strong);
  background: var(--surface);
  box-shadow: var(--edge), var(--e1);
}
.panel-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}
.panel-title {
  margin: 0 0 3px;
  font-size: 14.5px;
  font-weight: 680;
  color: var(--txt);
}
.panel-desc {
  margin: 0;
  max-width: 760px;
  color: var(--txt-3);
  font-size: 11.5px;
  line-height: 1.6;
}
.panel-meta {
  flex: none;
  font-size: 10px;
  color: var(--txt-3);
}
.card {
  padding: 16px 18px;
  border-radius: 16px;
  border: 1px solid var(--line-strong);
  background: var(--surface);
  box-shadow: var(--edge), var(--e1);
}
.card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}
.card-title {
  margin: 0 0 3px;
  font-size: 14.5px;
  font-weight: 680;
  color: var(--txt);
}
.doc-filters {
  flex: none;
  display: flex;
  align-items: center;
  gap: 7px;
}
.filter-select {
  height: 30px;
  padding: 0 10px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.22);
  color: var(--txt);
  font-size: 11.5px;
  cursor: pointer;
}
.filter-select:hover {
  border-color: var(--line-strong);
}
.ghost-action {
  height: 30px;
  padding: 0 12px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.03);
  color: var(--txt-2);
  font-size: 11.5px;
}
.ghost-action:hover {
  border-color: var(--line-strong);
  background: rgba(255, 255, 255, 0.06);
  color: var(--txt);
}
.hint {
  color: var(--txt-3);
  font-size: 11.5px;
  line-height: 1.6;
  margin: 0;
  max-width: 880px;
}
.form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.row-actions {
  display: flex;
  gap: 6px;
  flex-wrap: nowrap;
}
.err-cell {
  display: inline-block;
  max-width: 210px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  vertical-align: bottom;
}
.err {
  color: var(--danger, #b91c1c);
  font-size: 12px;
}
.result {
  background: #f9fafb;
  border-radius: 6px;
  padding: 10px;
  font-size: 12px;
  white-space: pre-wrap;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}
.search-bar {
  display: grid;
  grid-template-columns: minmax(280px, 1fr) 110px;
  gap: 12px;
  margin-bottom: 10px;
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
  color: #ff9b93;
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
.cite-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 10px;
}
.cite {
  border: 1px solid var(--line);
  border-radius: 11px;
  padding: 11px 13px;
  background: rgba(255, 255, 255, 0.022);
}
.cite-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.cite-head b {
  font-size: 12.5px;
  color: var(--txt);
}
.cite-body {
  margin: 7px 0 0;
  font-size: 12px;
  line-height: 1.72;
  color: var(--txt-2);
  white-space: pre-wrap;
}
.raw-items {
  margin-top: 10px;
  font-size: 11.5px;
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
  gap: 4px;
  padding: 4px;
  border: 1px solid var(--line);
  border-radius: 11px;
  background: rgba(0, 0, 0, 0.2);
}
.ks-tabs button {
  flex: 0 0 auto;
  height: 30px;
  padding: 0 14px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--txt-3);
  font-size: 12px;
  cursor: pointer;
  transition: background 0.18s ease, color 0.18s ease;
}
.ks-tabs button:hover {
  color: var(--txt);
  background: rgba(255, 255, 255, 0.05);
}
.ks-tabs button.on {
  color: var(--txt);
  background: rgba(145, 168, 204, 0.16);
  box-shadow: inset 0 0 0 1px rgba(145, 168, 204, 0.28);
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
  min-height: 30px;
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
</style>
