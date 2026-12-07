<script setup lang="ts">
/* 服务授权（业务配置）：用户/角色 × 知识库/资产范围/工具集/智能体 的可视化矩阵。
 * 后端：core/api/v1/service_authorization.py（/service-authorizations）。
 * 口径：全量替换保存；知识库按「整库」授权（库内全部文档可见），资产范围运行期生效，
 *       工具集/智能体为登记态（页面明示）。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import {
  COMMON_STATUS_LABELS,
  KNOWLEDGE_GRADE_LABELS,
  labelOf,
} from '@/utils/labels'
import {
  fetchServiceAuthCatalog,
  fetchServiceAuthDetail,
  fetchServiceAuthSubjects,
  saveServiceAuth,
} from '@/api/endpoints'
import type {
  ServiceAuthCatalogDto,
  ServiceAuthDetailDto,
  ServiceAuthSubjectDto,
} from '@/api/types'

type SubjectKind = 'USER' | 'ROLE'

interface SubjectOption {
  key: string
  type: SubjectKind
  id: number
  name: string
  subtitle: string
  status: string
  counts: string
}

const toast = useToastStore()

const catalog = ref<ServiceAuthCatalogDto | null>(null)
const summaries = ref<ServiceAuthSubjectDto[]>([])
const loading = ref(false)
const error = ref('')

const kind = ref<SubjectKind>('USER')
const search = ref('')
const current = ref<SubjectOption | null>(null)

const detail = ref<ServiceAuthDetailDto | null>(null)
const detailLoading = ref(false)
const saving = ref(false)
const saveError = ref('')

const selected = reactive({
  ks: [] as number[],
  scopes: [] as number[],
  tools: [] as number[],
  assistants: [] as number[],
})
const original = ref({
  ks: [] as number[],
  scopes: [] as number[],
  tools: [] as number[],
  assistants: [] as number[],
})

function message(e: unknown, fallback: string): string {
  if (e instanceof Error) {
    const d = (e as { details?: Record<string, unknown> }).details
    if (d?.reason === 'empty_scope') return '所选资产范围没有可用资产，请先调整范围'
    if (d?.reason === 'not_active') return '只能授权启用状态的资源'
    return e.message || fallback
  }
  return fallback
}

const summaryMap = computed(() => {
  const map = new Map<string, ServiceAuthSubjectDto>()
  for (const s of summaries.value) map.set(`${s.subjectType}:${s.subjectId}`, s)
  return map
})

function countText(s: ServiceAuthSubjectDto): string {
  const parts: string[] = []
  if (s.knowledgeSetCount) parts.push(`知识库 ${s.knowledgeSetCount}`)
  if (s.assetScopeCount) parts.push(`范围 ${s.assetScopeCount}`)
  if (s.toolSetCount) parts.push(`工具 ${s.toolSetCount}`)
  if (s.assistantCount) parts.push(`智能体 ${s.assistantCount}`)
  return parts.length ? parts.join(' · ') : '无有效授权'
}

const options = computed<SubjectOption[]>(() => {
  if (!catalog.value) return []
  const list: SubjectOption[] = []
  if (kind.value === 'USER') {
    for (const u of catalog.value.subjects.users) {
      const s = summaryMap.value.get(`USER:${u.userId}`)
      list.push({
        key: `USER:${u.userId}`,
        type: 'USER',
        id: u.userId,
        name: u.displayName || u.username,
        subtitle: `${u.username}${u.roles.length ? ' · ' + u.roles.join('/') : ''}`,
        status: u.status,
        counts: s ? countText(s) : '未授权',
      })
    }
  } else {
    for (const r of catalog.value.subjects.roles) {
      const s = summaryMap.value.get(`ROLE:${r.roleId}`)
      list.push({
        key: `ROLE:${r.roleId}`,
        type: 'ROLE',
        id: r.roleId,
        name: r.name,
        subtitle: r.code,
        status: r.status,
        counts: s ? countText(s) : '未授权',
      })
    }
  }
  const kw = search.value.trim().toLowerCase()
  return list
    .filter(
      (o) =>
        !kw ||
        o.name.toLowerCase().includes(kw) ||
        o.subtitle.toLowerCase().includes(kw),
    )
    .sort((a, b) => a.name.localeCompare(b.name))
})

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [c, s] = await Promise.all([fetchServiceAuthCatalog(), fetchServiceAuthSubjects()])
    catalog.value = c
    summaries.value = s
  } catch (e) {
    error.value = message(e, '服务授权数据加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(load)

async function selectSubject(opt: SubjectOption): Promise<void> {
  current.value = opt
  detailLoading.value = true
  saveError.value = ''
  try {
    const d = await fetchServiceAuthDetail(opt.type, opt.id)
    detail.value = d
    const next = {
      ks: d.knowledgeSets.map((x) => x.ksId),
      scopes: d.assetScopes.map((x) => x.scopeId),
      tools: d.toolSets.map((x) => x.toolSetId),
      assistants: d.assistants.map((x) => x.configId),
    }
    original.value = { ...next }
    selected.ks = [...next.ks]
    selected.scopes = [...next.scopes]
    selected.tools = [...next.tools]
    selected.assistants = [...next.assistants]
  } catch (e) {
    saveError.value = message(e, '授权详情加载失败')
  } finally {
    detailLoading.value = false
  }
}

function sorted(list: number[]): number[] {
  return [...list].sort((a, b) => a - b)
}

function diffOf(before: number[], after: number[]): { add: number[]; remove: number[] } {
  const b = new Set(before)
  const a = new Set(after)
  return {
    add: sorted(after.filter((x) => !b.has(x))),
    remove: sorted(before.filter((x) => !a.has(x))),
  }
}

const diffs = computed(() => ({
  ks: diffOf(original.value.ks, selected.ks),
  scopes: diffOf(original.value.scopes, selected.scopes),
  tools: diffOf(original.value.tools, selected.tools),
  assistants: diffOf(original.value.assistants, selected.assistants),
}))

const dirty = computed(
  () =>
    diffs.value.ks.add.length + diffs.value.ks.remove.length +
      diffs.value.scopes.add.length + diffs.value.scopes.remove.length +
      diffs.value.tools.add.length + diffs.value.tools.remove.length +
      diffs.value.assistants.add.length + diffs.value.assistants.remove.length >
    0,
)

const totalChanges = computed(
  () =>
    diffs.value.ks.add.length + diffs.value.scopes.add.length +
    diffs.value.tools.add.length + diffs.value.assistants.add.length +
    diffs.value.ks.remove.length + diffs.value.scopes.remove.length +
    diffs.value.tools.remove.length + diffs.value.assistants.remove.length,
)

function has(list: number[], id: number): boolean {
  return list.includes(id)
}

function toggle(list: number[], id: number): void {
  const i = list.indexOf(id)
  if (i >= 0) list.splice(i, 1)
  else list.push(id)
}

function reset(): void {
  selected.ks = [...original.value.ks]
  selected.scopes = [...original.value.scopes]
  selected.tools = [...original.value.tools]
  selected.assistants = [...original.value.assistants]
  saveError.value = ''
}

async function save(): Promise<void> {
  if (!current.value) return
  saving.value = true
  saveError.value = ''
  try {
    const result = await saveServiceAuth(current.value.type, current.value.id, {
      knowledgeSetIds: sorted(selected.ks),
      assetScopeIds: sorted(selected.scopes),
      toolSetIds: sorted(selected.tools),
      assistantIds: sorted(selected.assistants),
    })
    const d = result.authorization
    detail.value = d
    original.value = {
      ks: d.knowledgeSets.map((x) => x.ksId),
      scopes: d.assetScopes.map((x) => x.scopeId),
      tools: d.toolSets.map((x) => x.toolSetId),
      assistants: d.assistants.map((x) => x.configId),
    }
    toast.success(`已保存：新增 ${result.added} 项，撤销 ${result.revoked} 项${
      result.changed ? '，权限版本已递增' : '（无变化）'
    }`)
    summaries.value = await fetchServiceAuthSubjects()
  } catch (e) {
    saveError.value = message(e, '保存失败')
  } finally {
    saving.value = false
  }
}

async function clearAll(): Promise<void> {
  if (!current.value) return
  if (!window.confirm(`清空「${current.value.name}」的全部服务授权？`)) return
  selected.ks = []
  selected.scopes = []
  selected.tools = []
  selected.assistants = []
  await save()
}

const enforced = computed(() => {
  const map = new Map<string, boolean>()
  for (const d of catalog.value?.dimensions ?? []) map.set(d.resourceType, d.enforced)
  return map
})

function scopeLabel(scope: {
  name: string
  business: string | null
  environments: string[]
  assetCount: number
}): string {
  const parts: string[] = []
  if (scope.business) parts.push(`业务 ${scope.business}`)
  if (scope.environments.length) parts.push(`环境 ${scope.environments.join('/')}`)
  if (scope.assetCount) parts.push(`显式资产 ${scope.assetCount}`)
  return parts.length ? `${scope.name}（${parts.join('，')}）` : scope.name
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <p class="page-kicker">业务配置 · 授权矩阵</p>
        <h1 class="page-title">服务授权</h1>
        <p class="page-desc">按用户或角色分配知识库、资产范围、工具集与智能体；知识库按整库授权，保存为全量替换并即时重算权限版本。</p>
      </div>
      <BaseButton @click="load">刷新目录</BaseButton>
    </header>

    <ErrorState v-if="error" :text="error" @retry="load" />

    <div v-else class="layout">
      <aside class="subjects">
        <div class="subject-head">
          <div class="tabs">
            <button type="button" :class="{ on: kind === 'USER' }" @click="kind = 'USER'">用户</button>
            <button type="button" :class="{ on: kind === 'ROLE' }" @click="kind = 'ROLE'">角色</button>
          </div>
          <BaseInput v-model="search" placeholder="搜索名称/账号" />
        </div>
        <p v-if="loading" class="hint">加载中…</p>
        <ul v-else class="subject-list">
          <li
            v-for="opt in options"
            :key="opt.key"
            :class="{ active: current?.key === opt.key }"
            @click="selectSubject(opt)"
          >
            <div class="row1">
              <strong>{{ opt.name }}</strong>
              <StatusTag :tone="opt.status === 'ACTIVE' ? 'ok' : 'neutral'" :text="labelOf(COMMON_STATUS_LABELS, opt.status)" />
            </div>
            <div class="row2">{{ opt.subtitle }}</div>
            <div class="row3">{{ opt.counts }}</div>
          </li>
        </ul>
        <p v-if="!loading && options.length === 0" class="hint">没有匹配的用户或角色</p>
      </aside>

      <main class="matrix">
        <div v-if="!current" class="placeholder">
          选择左侧用户或角色，右侧按维度勾选授权资源。
        </div>
        <template v-else>
          <div class="matrix-head">
            <div>
              <h2>{{ current.name }}</h2>
              <p>{{ current.type === 'USER' ? '用户' : '角色' }} · {{ current.subtitle }}</p>
            </div>
            <div class="ops">
              <BaseButton :disabled="!dirty" @click="reset">撤销改动</BaseButton>
              <BaseButton type="danger" :loading="saving" @click="clearAll">清空并保存</BaseButton>
              <BaseButton type="primary" :loading="saving" :disabled="!dirty" @click="save">
                保存授权{{ dirty ? `（${totalChanges} 项）` : '' }}
              </BaseButton>
            </div>
          </div>

          <p v-if="saveError" class="error-text">{{ saveError }}</p>
          <p v-if="detailLoading" class="hint">授权详情加载中…</p>

          <section class="dim">
            <header>
              <h3>知识库</h3>
              <span class="badge ok">运行期生效</span>
              <em>整库授权：勾选后该库内全部文档在检索时可见</em>
            </header>
            <div class="checks">
              <label
                v-for="k in catalog?.resources.knowledgeSets ?? []"
                :key="k.ksId"
                :class="['check', { on: has(selected.ks, k.ksId), off: k.status !== 'ACTIVE' }]"
              >
                <input
                  type="checkbox"
                  :checked="has(selected.ks, k.ksId)"
                  :disabled="k.status !== 'ACTIVE'"
                  @change="toggle(selected.ks, k.ksId)"
                />
                <span class="name">{{ k.name }}</span>
                <span class="meta">
                  {{ k.category || '未分类' }} · {{ labelOf(KNOWLEDGE_GRADE_LABELS, k.grade) }} ·
                  {{ labelOf(COMMON_STATUS_LABELS, k.status) }}
                </span>
              </label>
              <span v-if="!(catalog?.resources.knowledgeSets ?? []).length" class="hint">
                暂无知识库，请先在「知识库」中创建
              </span>
            </div>
          </section>

          <section class="dim">
            <header>
              <h3>资产范围</h3>
              <span class="badge ok">运行期生效</span>
              <em>保存时展开为逐资产授权；事件与拓扑按资产裁剪</em>
            </header>
            <div class="checks">
              <label
                v-for="s in catalog?.resources.assetScopes ?? []"
                :key="s.scopeId"
                :class="['check', { on: has(selected.scopes, s.scopeId), off: s.status !== 'ACTIVE' }]"
              >
                <input
                  type="checkbox"
                  :checked="has(selected.scopes, s.scopeId)"
                  :disabled="s.status !== 'ACTIVE'"
                  @change="toggle(selected.scopes, s.scopeId)"
                />
                <span class="name">{{ scopeLabel(s) }}</span>
                <span class="meta">{{ labelOf(COMMON_STATUS_LABELS, s.status) }}</span>
              </label>
              <span v-if="!(catalog?.resources.assetScopes ?? []).length" class="hint">
                暂无资产范围，请先在「智能体发布」中维护
              </span>
            </div>
          </section>

          <section class="dim">
            <header>
              <h3>工具集</h3>
              <span class="badge" :class="enforced.get('TOOL_SET') ? 'ok' : 'warn'">
                {{ enforced.get('TOOL_SET') ? '运行期生效' : '登记态' }}
              </span>
              <em>当前运行期按工具权限码校验，工具集授权待执行器接入</em>
            </header>
            <div class="checks">
              <label
                v-for="t in catalog?.resources.toolSets ?? []"
                :key="t.toolSetId"
                :class="['check', { on: has(selected.tools, t.toolSetId), off: t.status !== 'ACTIVE' }]"
              >
                <input
                  type="checkbox"
                  :checked="has(selected.tools, t.toolSetId)"
                  :disabled="t.status !== 'ACTIVE'"
                  @change="toggle(selected.tools, t.toolSetId)"
                />
                <span class="name">{{ t.name }}</span>
                <span class="meta">{{ t.tools.length }} 个工具</span>
              </label>
              <span v-if="!(catalog?.resources.toolSets ?? []).length" class="hint">
                暂无工具集，请先在「智能体发布」中维护
              </span>
            </div>
          </section>

          <section class="dim">
            <header>
              <h3>智能体</h3>
              <span class="badge" :class="enforced.get('ASSISTANT') ? 'ok' : 'warn'">
                {{ enforced.get('ASSISTANT') ? '运行期生效' : '登记态' }}
              </span>
              <em>当前按 assistant:* 权限码与发布指针控制，智能体授权待运行时接入</em>
            </header>
            <div class="checks">
              <label
                v-for="a in catalog?.resources.assistants ?? []"
                :key="a.configId"
                :class="['check', { on: has(selected.assistants, a.configId) }]"
              >
                <input
                  type="checkbox"
                  :checked="has(selected.assistants, a.configId)"
                  @change="toggle(selected.assistants, a.configId)"
                />
                <span class="name">{{ a.name }}</span>
                <span class="meta">{{ labelOf(COMMON_STATUS_LABELS, a.status) }}</span>
              </label>
              <span v-if="!(catalog?.resources.assistants ?? []).length" class="hint">
                暂无智能体配置
              </span>
            </div>
          </section>

          <section v-if="dirty" class="diff">
            <strong>本次变更预览</strong>
            <div class="diff-line">
              <span class="add">新增</span>
              <span>
                知识库 {{ diffs.ks.add.length }} · 资产范围 {{ diffs.scopes.add.length }} ·
                工具集 {{ diffs.tools.add.length }} · 智能体 {{ diffs.assistants.add.length }}
              </span>
            </div>
            <div class="diff-line">
              <span class="del">撤销</span>
              <span>
                知识库 {{ diffs.ks.remove.length }} · 资产范围 {{ diffs.scopes.remove.length }} ·
                工具集 {{ diffs.tools.remove.length }} · 智能体 {{ diffs.assistants.remove.length }}
              </span>
            </div>
            <p class="hint">
              保存为全量替换：未勾选的资源会被置为 REVOKED（保留历史），受影响的用户 perm_version 递增。
            </p>
          </section>

          <section v-if="detail && detail.ungroupedAssets.length" class="diff">
            <strong>历史逐资产授权（非范围展开）</strong>
            <p class="hint">
              {{ detail.ungroupedAssets.map((a) => a.name).join('、') }}；保存后会被本次范围选择替换。
            </p>
          </section>
        </template>
      </main>
    </div>
  </div>
</template>

<style scoped>
.page { width: 100%; }
.page-kicker { margin-bottom: 6px; color: var(--acc); font: 9.5px/1 var(--font-mono); letter-spacing: 0.18em; text-transform: uppercase; }
.layout { display: grid; grid-template-columns: 316px 1fr; gap: 16px; margin-top: 16px; align-items: start; }
.subjects {
  border: 1px solid var(--line-strong);
  border-radius: 16px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.035), rgba(255, 255, 255, 0) 32%), rgba(14, 19, 23, 0.6);
  box-shadow: var(--edge), var(--e1);
  overflow: hidden;
  background-clip: padding-box;
}
.subject-head { display: flex; flex-direction: column; gap: 10px; padding: 13px; border-bottom: 1px solid var(--line); }
.tabs { display: inline-flex; padding: 3px; border: 1px solid var(--line); border-radius: 10px; width: fit-content; background: rgba(0, 0, 0, 0.2); }
.tabs button { padding: 5px 16px; border: 0; border-radius: 7px; background: none; color: var(--txt-2); font-size: 12px; cursor: pointer; transition: background 150ms ease, color 150ms ease; }
.tabs button.on { background: rgba(145, 168, 204, 0.16); color: var(--acc); box-shadow: inset 0 0 0 1px rgba(145, 168, 204, 0.24); }
.subject-list { list-style: none; margin: 0; padding: 6px; max-height: calc(100vh - 280px); overflow: auto; }
.subject-list li { display: flex; flex-direction: column; gap: 3px; padding: 10px; border-radius: 10px; cursor: pointer; transition: background 150ms ease; }
.subject-list li:hover { background: rgba(255, 255, 255, 0.045); }
.subject-list li.active { background: rgba(145, 168, 204, 0.12); box-shadow: inset 2px 0 0 var(--acc); }
.row1 { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.row1 strong { font-size: 12.5px; font-weight: 560; }
.row2 { color: var(--txt-3); font-family: var(--font-mono); font-size: 11px; }
.row3 { color: var(--txt-3); font-size: 11px; }
.matrix {
  border: 1px solid var(--line-strong);
  border-radius: 16px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.035), rgba(255, 255, 255, 0) 32%), rgba(14, 19, 23, 0.6);
  box-shadow: var(--edge), var(--e1);
  padding: 18px;
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 320px;
  background-clip: padding-box;
}
.placeholder { margin: auto; color: var(--txt-3); font-size: 12.5px; text-align: center; line-height: 1.8; }
.matrix-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
.matrix-head h2 { font-size: 17px; font-weight: 650; letter-spacing: -0.02em; }
.matrix-head p { margin-top: 4px; color: var(--txt-3); font-size: 11.5px; }
.ops { display: inline-flex; gap: 8px; flex-wrap: wrap; }
.error-text { color: var(--sev); font-size: 12px; }
.hint { color: var(--txt-3); font-size: 11.5px; line-height: 1.65; }
.dim { border: 1px solid var(--line); border-radius: 12px; overflow: hidden; background: rgba(0, 0, 0, 0.14); }
.dim > header { display: flex; align-items: center; gap: 10px; padding: 10px 12px; background: rgba(255, 255, 255, 0.035); flex-wrap: wrap; }
.dim > header h3 { font-size: 12.5px; font-weight: 600; }
.dim > header em { color: var(--txt-3); font-size: 11px; font-style: normal; }
.badge { padding: 1px 8px; border-radius: 999px; border: 1px solid var(--line); font-size: 10.5px; color: var(--txt-3); }
.badge.ok { border-color: rgba(63, 185, 128, .45); color: var(--ok); }
.badge.warn { border-color: rgba(230, 180, 80, .5); color: var(--warn); }
.checks { display: grid; grid-template-columns: 1fr 1fr; gap: 2px; padding: 8px; }
.check { display: flex; align-items: center; gap: 8px; padding: 7px 8px; border-radius: 8px; cursor: pointer; font-size: 12px; }
.check:hover { background: rgba(255, 255, 255, 0.045); }
.check.on { background: rgba(145, 168, 204, 0.1); }
.check.off { opacity: .5; cursor: not-allowed; }
.check input { accent-color: var(--acc); }
.check .name { color: var(--txt); }
.check .meta { margin-left: auto; color: var(--txt-3); font-family: var(--font-mono); font-size: 10.5px; }
.diff { display: flex; flex-direction: column; gap: 8px; padding: 12px; border: 1px solid var(--line); border-radius: 12px; background: rgba(0, 0, 0, 0.2); font-size: 12px; }
.diff-line { display: flex; gap: 12px; }
.diff-line .add { color: var(--ok); }
.diff-line .del { color: var(--sev); }
@media (max-width: 980px) { .layout { grid-template-columns: 1fr; } .subject-list { max-height: 260px; } }
</style>
