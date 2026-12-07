<script setup lang="ts">
/* 知识库管理（业务配置）：知识库 CRUD（分类/分级）+ 检索策略表单 + 成员文档归库/移除。
 * 后端：core/api/v1/knowledge.py（/knowledge/sets*）+ core/modules/knowledge/service.py。
 * 交互口径：所有配置用表单填写，不出现 JSON 输入框；策略字段由后端目录下发。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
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
  deleteKnowledgeSet,
  fetchKnowledgeDocuments,
  fetchKnowledgeSetMembers,
  fetchKnowledgeSets,
  fetchKnowledgeSetPolicyFields,
  removeKnowledgeSetMember,
  updateKnowledgeSet,
} from '@/api/endpoints'
import type {
  KnowledgeDocumentRowDto,
  KnowledgeSetDto,
  KnowledgeSetMemberDto,
  KnowledgeSetPolicyFieldDto,
} from '@/api/types'

const sets = ref<KnowledgeSetDto[]>([])
const fields = ref<KnowledgeSetPolicyFieldDto[]>([])
const loading = ref(false)
const error = ref('')
const toast = useToastStore()
const keyword = ref('')
const statusFilter = ref('ALL')

const columns: TableColumn[] = [
  { key: 'name', title: '知识库名称' },
  { key: 'category', title: '分类', width: '120px' },
  { key: 'grade', title: '分级', width: '80px' },
  { key: 'status', title: '状态', width: '92px' },
  { key: 'documentCount', title: '文档', width: '72px', align: 'right' },
  { key: 'retriever', title: '检索策略', width: '230px', mono: true },
  { key: 'refs', title: '引用', width: '130px' },
  { key: 'revision', title: '修订', width: '64px', align: 'right' },
  { key: 'actions', title: '操作', width: '250px' },
]

const POLICY_GROUPS: { title: string; hint: string; keys: string[] }[] = [
  {
    title: '召回通道',
    hint: '向量/关键词各取前 K 条，再按 RRF 融合；精确匹配用于编号类查询',
    keys: ['vector_top_k', 'keyword_top_k', 'rrf_k', 'exact_enabled'],
  },
  {
    title: '重排与阈值',
    hint: '开启重排后对候选再排序；min_score 过低的片段会被丢弃',
    keys: ['rerank_enabled', 'rerank_top_n', 'min_score'],
  },
  {
    title: '上下文与索引',
    hint: '父块扩展补全上下文；budget_tokens 控制送入模型的上限',
    keys: ['parent_expand', 'budget_tokens', 'ef'],
  },
]

const fieldMap = computed(() => {
  const map = new Map<string, KnowledgeSetPolicyFieldDto>()
  for (const f of fields.value) map.set(f.key, f)
  return map
})

const policyGroups = computed(() =>
  POLICY_GROUPS.map((g) => ({
    ...g,
    fields: g.keys.map((k) => fieldMap.value.get(k)).filter(Boolean) as KnowledgeSetPolicyFieldDto[],
  })).filter((g) => g.fields.length > 0),
)

function message(e: unknown, fallback: string): string {
  if (e instanceof Error) {
    const details = (e as { details?: Record<string, unknown> }).details
    const reason = details?.reason
    if (reason === 'has_active_members') return '知识库内仍有未下架的文档，请先下架文档或把它们移出知识库'
    if (reason === 'referenced_by_assistant') return '仍有智能体配置引用该知识集，请先解除引用'
    if (reason === 'referenced_by_wiki_source') return '仍有 Wiki 同步源引用该知识集，请先解除引用'
    if (reason === 'duplicate') return '名称已存在，请换一个名称'
    return e.message || fallback
  }
  return fallback
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [list, catalog] = await Promise.all([
      fetchKnowledgeSets({
        includeDisabled: true,
        status: statusFilter.value === 'ALL' ? undefined : statusFilter.value,
        keyword: keyword.value.trim() || undefined,
      }),
      fields.value.length ? Promise.resolve(fields.value) : fetchKnowledgeSetPolicyFields(),
    ])
    sets.value = list
    fields.value = catalog
  } catch (e) {
    error.value = message(e, '知识集加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(load)

function resetFilters(): void {
  keyword.value = ''
  statusFilter.value = 'ALL'
  void load()
}

function policySummary(row: KnowledgeSetDto): string {
  const cfg = row.retrieverConfig ?? {}
  const rawV = cfg.vector_top_k
  const rawK = cfg.keyword_top_k
  const v = rawV === undefined || rawV === null || rawV === '' ? '—' : String(rawV)
  const k = rawK === undefined || rawK === null || rawK === '' ? '—' : String(rawK)
  const rerank = cfg.rerank_enabled ? '重排开' : '重排关'
  return `向量 ${v} / 关键词 ${k} · ${rerank}`
}

function fmtCount(value: unknown): string {
  const n = Number(value)
  return Number.isFinite(n) ? String(n) : '—'
}

function refSummary(row: KnowledgeSetDto): string {
  const parts: string[] = []
  if (row.assistantRefCount) parts.push(`助手 ${row.assistantRefCount}`)
  if (row.wikiRefCount) parts.push(`Wiki ${row.wikiRefCount}`)
  return parts.length ? parts.join(' · ') : '—'
}

/* ---------- 新建 / 编辑（检索策略表单） ---------- */
const editorOpen = ref(false)
const saving = ref(false)
const editing = ref<KnowledgeSetDto | null>(null)
const form = reactive({
  name: '',
  category: '',
  grade: 'INTERNAL',
  status: 'ACTIVE' as 'ACTIVE' | 'DISABLED',
})
const policy = reactive<Record<string, number | boolean>>({})
const formError = ref('')

function initPolicy(base?: Record<string, unknown>): void {
  for (const key of Object.keys(policy)) delete policy[key]
  for (const f of fields.value) {
    const raw = base?.[f.key]
    if (f.type === 'bool') policy[f.key] = typeof raw === 'boolean' ? raw : Boolean(f.default)
    else policy[f.key] = typeof raw === 'number' ? raw : Number(f.default)
  }
}

function openCreate(): void {
  editing.value = null
  form.name = ''
  form.category = ''
  form.grade = 'INTERNAL'
  form.status = 'ACTIVE'
  formError.value = ''
  initPolicy()
  editorOpen.value = true
}

function openEdit(row: KnowledgeSetDto): void {
  editing.value = row
  form.name = row.name
  form.category = row.category ?? ''
  form.grade = row.grade ?? 'INTERNAL'
  form.status = row.status === 'DISABLED' ? 'DISABLED' : 'ACTIVE'
  formError.value = ''
  initPolicy(row.retrieverConfig)
  editorOpen.value = true
}

function setNumber(key: string, event: Event): void {
  const raw = Number((event.target as HTMLInputElement).value)
  policy[key] = Number.isFinite(raw) ? raw : 0
}

function setBool(key: string, event: Event): void {
  policy[key] = (event.target as HTMLInputElement).checked
}

async function save(): Promise<void> {
  formError.value = ''
  if (!form.name.trim()) {
    formError.value = '请填写知识库名称'
    return
  }
  saving.value = true
  try {
    if (editing.value) {
      await updateKnowledgeSet(editing.value.ksId, {
        name: form.name.trim(),
        category: form.category.trim() || null,
        grade: form.grade,
        retrieverConfig: { ...policy },
        status: form.status,
        expectedRevision: editing.value.revision,
      })
      toast.success('知识库已更新')
    } else {
      await createKnowledgeSet({
        name: form.name.trim(),
        category: form.category.trim() || null,
        grade: form.grade,
        retrieverConfig: { ...policy },
      })
      toast.success('知识库已创建，可在成员管理中把文档归入该库')
    }
    editorOpen.value = false
    await load()
  } catch (e) {
    formError.value = message(e, '保存失败')
  } finally {
    saving.value = false
  }
}

async function remove(row: KnowledgeSetDto): Promise<void> {
  if (!window.confirm(`删除知识集「${row.name}」？仍有成员或被助手/Wiki 引用时会被拒绝。`)) return
  try {
    await deleteKnowledgeSet(row.ksId)
    toast.success('知识集已删除')
    await load()
  } catch (e) {
    toast.error(message(e, '删除失败'))
  }
}

/* ---------- 成员管理 ---------- */
const memberOpen = ref(false)
const memberLoading = ref(false)
const memberError = ref('')
const current = ref<KnowledgeSetDto | null>(null)
const members = ref<KnowledgeSetMemberDto[]>([])
const docs = ref<KnowledgeDocumentRowDto[]>([])
const pickedVersion = ref('')
const adding = ref(false)

const memberColumns: TableColumn[] = [
  { key: 'title', title: '文档' },
  { key: 'docType', title: '类型', width: '72px' },
  { key: 'version', title: '版本', width: '64px', mono: true },
  { key: 'versionStatus', title: '版本状态', width: '120px' },
  { key: 'publishedAt', title: '发布时间', width: '160px', mono: true },
  { key: 'actions', title: '操作', width: '90px' },
]

const availableDocs = computed(() => {
  const used = new Set(members.value.map((m) => m.documentVersionId))
  return docs.value.filter((d) => !used.has(d.docVersionId))
})

async function openMembers(row: KnowledgeSetDto): Promise<void> {
  current.value = row
  memberOpen.value = true
  memberLoading.value = true
  memberError.value = ''
  pickedVersion.value = ''
  try {
    const [rows, page] = await Promise.all([
      fetchKnowledgeSetMembers(row.ksId),
      fetchKnowledgeDocuments({ page: 1, pageSize: 200 }),
    ])
    members.value = rows
    docs.value = page.items
  } catch (e) {
    memberError.value = message(e, '成员加载失败')
  } finally {
    memberLoading.value = false
  }
}

async function addMember(): Promise<void> {
  if (!current.value || !pickedVersion.value) return
  adding.value = true
  memberError.value = ''
  try {
    await addKnowledgeSetMember(current.value.ksId, Number(pickedVersion.value))
    toast.success('文档已挂载到知识集')
    pickedVersion.value = ''
    await openMembers(current.value)
    await load()
  } catch (e) {
    memberError.value = message(e, '挂载失败')
  } finally {
    adding.value = false
  }
}

async function removeMember(row: KnowledgeSetMemberDto): Promise<void> {
  if (!current.value) return
  if (!window.confirm(`从知识集移除「${row.title}」？仅解除成员关系，不下架文档。`)) return
  memberError.value = ''
  try {
    await removeKnowledgeSetMember(current.value.ksId, row.documentVersionId)
    toast.success('已从知识集移除（文档与向量不变）')
    await openMembers(current.value)
    await load()
  } catch (e) {
    memberError.value = message(e, '移除失败')
  }
}

function fmt(value: string | null): string {
  return value ? value.replace('T', ' ').slice(0, 19) : '—'
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <p class="page-kicker">业务配置 · 知识资产</p>
        <h1 class="page-title">知识集构建</h1>
        <p class="page-desc">维护知识集与检索策略，挂载文档版本；授权与检索按知识集过滤，移除文档不会下架原件。</p>
      </div>
      <BaseButton type="primary" @click="openCreate">新建知识集</BaseButton>
    </header>

    <section class="scope-note">
      <div>
        <b>知识集 = 文档资料目录</b>
        <p>按库挂载文档版本，检索与授权按「整库」生效；移除成员只解除归属，不会下架 MinIO 原件。</p>
      </div>
      <div>
        <b>图谱不挂在知识集上</b>
        <p>
          图谱回答“谁依赖谁、故障影响谁”这类关系问题，入口是智能体的
          <code>graph.query</code> 工具，按工具集 / 资产范围授权；把图库绑到知识集不会产生任何检索结果。
        </p>
      </div>
    </section>

    <div class="toolbar">
      <BaseInput v-model="keyword" label="搜索" placeholder="按名称过滤" />
      <label class="select-field">
        <span>状态</span>
        <select v-model="statusFilter" @change="load">
          <option value="ALL">全部</option>
          <option value="ACTIVE">启用</option>
          <option value="DISABLED">停用</option>
        </select>
      </label>
      <BaseButton @click="load">查询</BaseButton>
      <BaseButton @click="resetFilters">重置</BaseButton>
      <span class="total">共 {{ sets.length }} 个知识集</span>
    </div>

    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable v-else :columns="columns" :rows="sets" :loading="loading" row-key="ksId">
      <template #cell-status="{ value }">
        <StatusTag :tone="value === 'ACTIVE' ? 'ok' : 'neutral'" :text="labelOf(KNOWLEDGE_STATUS_LABELS, value)" />
      </template>
      <template #cell-documentCount="{ value }">{{ fmtCount(value) }}</template>
      <template #cell-retriever="{ row }">
        <span class="mono">{{ policySummary(row as KnowledgeSetDto) }}</span>
      </template>
      <template #cell-refs="{ row }">
        <span class="mono">{{ refSummary(row as KnowledgeSetDto) }}</span>
      </template>
      <template #cell-actions="{ row }">
        <span class="ops">
          <BaseButton @click.stop="openMembers(row as KnowledgeSetDto)">成员</BaseButton>
          <BaseButton @click.stop="openEdit(row as KnowledgeSetDto)">编辑</BaseButton>
          <BaseButton type="danger" @click.stop="remove(row as KnowledgeSetDto)">删除</BaseButton>
        </span>
      </template>
    </BaseTable>

    <!-- 新建 / 编辑：检索策略表单（字段由后端目录下发） -->
    <BaseDrawer
      v-model:open="editorOpen"
      :title="editing ? `编辑知识集 · ${editing.name}` : '新建知识集'"
      :width="720"
    >
      <div class="form">
        <BaseInput v-model="form.name" label="知识集名称" placeholder="如：数据库运维手册" />
        <label v-if="editing" class="select-field">
          <span>状态</span>
          <select v-model="form.status">
            <option value="ACTIVE">启用</option>
            <option value="DISABLED">停用（被助手引用时不允许）</option>
          </select>
        </label>

        <p class="section-title">检索策略</p>
        <section v-for="group in policyGroups" :key="group.title" class="policy-group">
          <header>
            <strong>{{ group.title }}</strong>
            <span>{{ group.hint }}</span>
          </header>
          <div class="policy-grid">
            <template v-for="f in group.fields" :key="f.key">
              <label v-if="f.type === 'bool'" class="policy-item switch">
                <span class="policy-label">{{ f.key }}</span>
                <span class="switch-row">
                  <input
                    type="checkbox"
                    :checked="Boolean(policy[f.key])"
                    @change="setBool(f.key, $event)"
                  />
                  <em>{{ policy[f.key] ? '开启' : '关闭' }}</em>
                </span>
              </label>
              <label v-else class="policy-item">
                <span class="policy-label">{{ f.key }}</span>
                <span class="number-row">
                  <input
                    type="number"
                    :value="Number(policy[f.key])"
                    :min="f.min ?? undefined"
                    :max="f.max ?? undefined"
                    :step="f.type === 'float' ? 0.05 : 1"
                    @input="setNumber(f.key, $event)"
                  />
                  <em v-if="f.min != null || f.max != null">{{ f.min }} ~ {{ f.max }}</em>
                </span>
              </label>
            </template>
          </div>
        </section>
        <p class="hint">
          策略保存为完整配置；编辑时只改动的字段会合并到原策略，未出现的字段保持当前值。
        </p>
        <p v-if="formError" class="error-text">{{ formError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="editorOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="saving" @click="save">
          {{ editing ? '保存修改' : '创建' }}
        </BaseButton>
      </template>
    </BaseDrawer>

    <!-- 成员管理 -->
    <BaseDrawer
      v-model:open="memberOpen"
      :title="`成员文档 · ${current?.name ?? ''}`"
      :width="860"
    >
      <div class="members">
        <section class="add-row">
          <label class="select-field grow">
            <span>挂载文档版本</span>
            <select v-model="pickedVersion">
              <option value="">选择文档</option>
              <option v-for="d in availableDocs" :key="d.docVersionId" :value="String(d.docVersionId)">
                {{ d.title }}（{{ labelOf(DOC_TYPE_LABELS, d.docType) }} · v{{ d.version }} · {{ labelOf(DOC_STATUS_LABELS, d.versionStatus) }}）
              </option>
            </select>
          </label>
          <BaseButton type="primary" :loading="adding" :disabled="!pickedVersion" @click="addMember">
            挂载
          </BaseButton>
          <BaseButton @click="current && openMembers(current)">刷新</BaseButton>
        </section>
        <p v-if="memberLoading" class="hint">加载中…</p>
        <p v-if="memberError" class="error-text">{{ memberError }}</p>
        <EmptyState v-if="!memberLoading && members.length === 0" text="该知识集还没有成员文档" />
        <BaseTable
          v-else
          :columns="memberColumns"
          :rows="members"
          :loading="memberLoading"
          row-key="memberId"
        >
          <template #cell-publishedAt="{ value }">
            <span class="mono">{{ fmt(value as string | null) }}</span>
          </template>
          <template #cell-actions="{ row }">
            <BaseButton type="danger" @click.stop="removeMember(row as KnowledgeSetMemberDto)">
              移除
            </BaseButton>
          </template>
        </BaseTable>
        <p class="hint">
          移除只把成员关系置为 REMOVED：文档、版本、chunk 与向量都不变；重新挂载即可恢复。
        </p>
      </div>
      <template #footer>
        <BaseButton @click="memberOpen = false">关闭</BaseButton>
      </template>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.page { width: 100%; }
.page-kicker { margin-bottom: 6px; color: var(--acc); font: 9.5px/1 var(--font-mono); letter-spacing: 0.18em; text-transform: uppercase; }
.scope-note {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  margin: 0 0 16px;
}
.scope-note > div {
  padding: 13px 15px;
  border: 1px solid var(--line);
  border-radius: 13px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.035), rgba(255, 255, 255, 0));
  box-shadow: var(--edge);
}
.scope-note b { font-size: 12.5px; color: var(--txt); font-weight: 620; }
.scope-note p { margin-top: 6px; font-size: 11.5px; line-height: 1.65; color: var(--txt-2); }
.scope-note code { font: 11px var(--font-mono); color: var(--acc); }
@media (max-width: 900px) {
  .scope-note { grid-template-columns: 1fr; }
}
.toolbar {
  min-height: 58px;
  display: flex;
  align-items: flex-end;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 14px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.028);
  box-shadow: var(--edge);
}
.toolbar :deep(.ui-field) { width: 220px; }
.select-field { display: flex; flex-direction: column; gap: 5px; }
.select-field > span { color: var(--txt-3); font-size: 10.5px; letter-spacing: 0.04em; }
.select-field select { height: 34px; padding: 0 10px; border: 1px solid var(--line); border-radius: 8px; background: rgba(0, 0, 0, 0.24); color: var(--txt); font-size: 12.5px; }
.select-field.grow { flex: 1; }
.total { margin-left: auto; color: var(--txt-3); font-size: 12px; }
.mono { font-family: var(--font-mono); font-size: 11.5px; color: var(--txt-2); }
.ops { display: inline-flex; gap: 6px; }
.form { display: flex; flex-direction: column; gap: 16px; }
.section-title { margin-top: 4px; color: var(--txt); font-size: 13px; font-weight: 500; }
.policy-group { border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
.policy-group > header { display: flex; flex-direction: column; gap: 2px; padding: 9px 12px; background: var(--panel-2); }
.policy-group > header strong { font-size: 12.5px; font-weight: 500; }
.policy-group > header span { color: var(--txt-3); font-size: 11.5px; }
.policy-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px 16px; padding: 12px; }
.policy-item { display: flex; align-items: center; justify-content: space-between; gap: 12px; min-height: 30px; }
.policy-label { color: var(--txt-2); font-family: var(--font-mono); font-size: 11.5px; }
.number-row { display: inline-flex; align-items: center; gap: 8px; }
.number-row input { width: 96px; height: 32px; padding: 0 8px; border: 1px solid var(--line); border-radius: 6px; background: var(--panel-2); color: var(--txt); font-size: 12.5px; }
.number-row em { color: var(--txt-3); font-size: 11px; font-style: normal; }
.switch-row { display: inline-flex; align-items: center; gap: 8px; }
.switch-row input { width: 16px; height: 16px; accent-color: var(--acc); }
.switch-row em { color: var(--txt-3); font-size: 11.5px; font-style: normal; }
.hint { color: var(--txt-3); font-size: 12px; line-height: 1.6; }
.error-text { color: var(--sev); font-size: 12px; }
.members { display: flex; flex-direction: column; gap: 14px; }
.add-row { display: flex; align-items: flex-end; gap: 10px; }
</style>
