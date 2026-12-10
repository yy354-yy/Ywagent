<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import AppIcon from '@/components/icons/AppIcon.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import MoreActions from '@/components/ui/MoreActions.vue'
import BaseSwitch from '@/components/ui/BaseSwitch.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { COMMON_STATUS_LABELS, labelOf } from '@/utils/labels'
import {
  createRole,
  deleteRole,
  fetchPermissions,
  fetchRolePermissions,
  fetchRoles,
  setRolePermissions,
  updateRole,
  type AdminRow,
  type PermissionDto,
} from '@/api/endpoints'

const toast = useToastStore()

const roles = ref<AdminRow[]>([])
const catalog = ref<PermissionDto[]>([])
const loading = ref(false)
const error = ref('')

const columns: TableColumn[] = [
  { key: 'name', title: '角色名称', width: '180px' },
  { key: 'code', title: '编码', width: '200px', mono: true },
  { key: 'permissionCount', title: '权限数', width: '90px', align: 'right' },
  { key: 'userCount', title: '成员', width: '80px', align: 'right' },
  { key: 'builtin', title: '类型', width: '90px' },
  { key: 'status', title: '状态', width: '96px' },
  { key: 'actions', title: '操作', width: '230px' },
]

const message = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [r, p] = await Promise.all([fetchRoles(), fetchPermissions()])
    roles.value = r
    catalog.value = p
  } catch (e) {
    error.value = message(e, '角色数据加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(load)

/** 手动刷新：清掉上一次的保存提示，避免误导 */
function refresh(): void {
  void load()
}

/* ---------- 角色元信息 ---------- */
const metaOpen = ref(false)
const saving = ref(false)
const editing = ref<AdminRow | null>(null)
const meta = reactive({ code: '', name: '', description: '', status: 'ACTIVE' })

function beginCreate(): void {
  editing.value = null
  Object.assign(meta, { code: '', name: '', description: '', status: 'ACTIVE' })
  metaOpen.value = true
}

function beginEdit(row: AdminRow): void {
  editing.value = row
  Object.assign(meta, {
    code: String(row.code ?? ''),
    name: String(row.name ?? ''),
    description: String(row.description ?? ''),
    status: String(row.status ?? 'ACTIVE'),
  })
  metaOpen.value = true
}

async function saveMeta(): Promise<void> {
  if (!meta.name.trim()) {
    toast.error('请填写角色名称')
    return
  }
  if (!editing.value && !meta.code.trim()) {
    toast.error('请填写角色编码')
    return
  }
  saving.value = true
  try {
    if (editing.value) {
      await updateRole(Number(editing.value.roleId), {
        name: meta.name.trim(),
        description: meta.description.trim() || null,
        status: meta.status,
        expectedRevision: Number(editing.value.revision ?? 1),
      })
      toast.success('角色已更新')
      metaOpen.value = false
      await load()
    } else {
      await createRole({
        code: meta.code.trim(),
        name: meta.name.trim(),
        description: meta.description.trim() || null,
      })
      toast.success('角色已创建，请继续勾选权限')
      metaOpen.value = false
      await load()
      // 新建后直接进入权限配置，省去再点一次「权限」
      const created = roles.value.find((r) => String(r.code) === meta.code.trim())
      if (created) await openPerms(created)
    }
  } catch (e) {
    toast.error(message(e, '保存失败'))
  } finally {
    saving.value = false
  }
}

async function remove(row: AdminRow): Promise<void> {
  if (!window.confirm(`删除角色「${row.name}」？有成员或内置角色时后端会拒绝。`)) return
  try {
    await deleteRole(Number(row.roleId))
    toast.success('角色已删除')
    await load()
  } catch (e) {
    toast.error(message(e, '删除失败'))
  }
}

/* ---------- 权限配置（中文模块分组 + 差异确认） ---------- */
const permOpen = ref(false)
const permLoading = ref(false)
const permSaving = ref(false)
const current = ref<AdminRow | null>(null)
const original = ref<string[]>([])
const selected = ref<string[]>([])
const filter = ref('')
const showCodes = ref(false)
const permError = ref('')
const collapsed = ref<Set<string>>(new Set())

const byCode = computed(() => new Map(catalog.value.map((p) => [p.code, p])))

interface PermissionGroup {
  key: string
  order: number
  items: PermissionDto[]
}

/** 搜索命中：中文名称、说明、权限码任一包含关键字 */
const filteredCatalog = computed(() => {
  const kw = filter.value.trim().toLowerCase()
  if (!kw) return catalog.value
  return catalog.value.filter((p) =>
    p.name.toLowerCase().includes(kw) ||
    p.description.toLowerCase().includes(kw) ||
    p.code.toLowerCase().includes(kw))
})

const groups = computed<PermissionGroup[]>(() => {
  const map = new Map<string, PermissionGroup>()
  for (const p of filteredCatalog.value) {
    const group = map.get(p.group) ?? { key: p.group, order: p.groupOrder ?? 99, items: [] }
    group.items.push(p)
    map.set(p.group, group)
  }
  return [...map.values()].sort((a, b) => a.order - b.order)
})

const moduleCount = computed(() => new Set(catalog.value.map((p) => p.group)).size)
const added = computed(() => selected.value.filter((c) => !original.value.includes(c)))
const removed = computed(() => original.value.filter((c) => !selected.value.includes(c)))
const dirty = computed(() => added.value.length > 0 || removed.value.length > 0)

function isAdded(code: string): boolean {
  return added.value.includes(code)
}
function isRemoved(code: string): boolean {
  return removed.value.includes(code)
}
function nameOf(code: string): string {
  return byCode.value.get(code)?.name ?? code
}
function groupTotal(key: string): number {
  return catalog.value.filter((p) => p.group === key).length
}
function groupSelected(key: string): number {
  return catalog.value.filter((p) => p.group === key && has(p.code)).length
}
function groupAllOn(items: PermissionDto[]): boolean {
  return items.length > 0 && items.every((p) => has(p.code))
}
function isCollapsed(key: string): boolean {
  return !filter.value.trim() && collapsed.value.has(key)
}
function toggleCollapse(key: string): void {
  const next = new Set(collapsed.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  collapsed.value = next
}
function expandAll(): void {
  collapsed.value = new Set()
}
function collapseAll(): void {
  collapsed.value = new Set(groups.value.map((g) => g.key))
}

async function openPerms(row: AdminRow): Promise<void> {
  current.value = row
  permOpen.value = true
  permLoading.value = true
  filter.value = ''
  showCodes.value = false
  permError.value = ''
  try {
    const codes = await fetchRolePermissions(Number(row.roleId))
    original.value = [...codes]
    selected.value = [...codes]
    // 没有任何已选权限的模块默认折叠，减少无关勾选项干扰
    const kept = catalog.value
      .filter((p) => codes.includes(p.code))
      .map((p) => p.group)
    collapsed.value = new Set(
      catalog.value.filter((p) => !kept.includes(p.group)).map((p) => p.group),
    )
  } catch (e) {
    permError.value = message(e, '权限加载失败，请关闭后重试')
  } finally {
    permLoading.value = false
  }
}

function has(code: string): boolean {
  return selected.value.includes(code)
}
function toggle(code: string): void {
  const i = selected.value.indexOf(code)
  if (i >= 0) selected.value.splice(i, 1)
  else selected.value.push(code)
}
function toggleGroup(items: PermissionDto[]): void {
  const allOn = groupAllOn(items)
  for (const p of items) {
    if (allOn) {
      const i = selected.value.indexOf(p.code)
      if (i >= 0) selected.value.splice(i, 1)
    } else if (!has(p.code)) {
      selected.value.push(p.code)
    }
  }
}
function clearAll(): void {
  selected.value = []
}

async function savePerms(): Promise<void> {
  if (!current.value) return
  permSaving.value = true
  try {
    await setRolePermissions(Number(current.value.roleId), selected.value)
    toast.success(`权限已保存（新增 ${added.value.length}，移除 ${removed.value.length}）`)
    permOpen.value = false
    await load()
  } catch (e) {
    toast.error(message(e, '权限保存失败'))
  } finally {
    permSaving.value = false
  }
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <p class="page-kicker">系统配置 · 权限矩阵</p>
        <h1 class="page-title">角色与权限</h1>
      </div>
      <div class="head-actions">
        <BaseButton @click="refresh">刷新</BaseButton>
        <BaseButton type="primary" @click="beginCreate">新建角色</BaseButton>
      </div>
    </header>

    <div class="toolbar">
      <span class="total">共 {{ roles.length }} 个角色 · {{ catalog.length }} 项权限 / {{ moduleCount }} 个模块</span>
    </div>

    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable v-else :columns="columns" :rows="roles" :loading="loading" row-key="roleId">
      <template #cell-builtin="{ value }">
        <span :class="['tag', value ? 'builtin' : '']">{{ value ? '内置' : '自定义' }}</span>
      </template>
      <template #cell-status="{ value }">
        <StatusTag :tone="value === 'ACTIVE' ? 'ok' : 'neutral'" :text="labelOf(COMMON_STATUS_LABELS, value)" />
      </template>
      <template #cell-actions="{ row }">
        <span class="ops">
          <BaseButton @click.stop="openPerms(row as AdminRow)">权限</BaseButton>
          <BaseButton @click.stop="beginEdit(row as AdminRow)">编辑</BaseButton>
          <MoreActions
            :actions="[
              { label: '删除', danger: true, disabled: Boolean((row as AdminRow).isBuiltin), onClick: () => remove(row as AdminRow) },
            ]"
          />
        </span>
      </template>
    </BaseTable>

    <BaseDrawer v-model:open="metaOpen" :title="editing ? '编辑角色' : '新建角色'" :width="560">
      <div class="form">
        <section class="form-sec">
          <div class="fs-title">基本信息</div>
          <div class="grid-2">
            <BaseInput v-model="meta.name" label="角色名称" placeholder="如：值班工程师" />
            <BaseInput
              v-model="meta.code"
              label="角色编码"
              placeholder="唯一编码，如：ops_oncall"
              :disabled="!!editing"
            />
          </div>
          <BaseInput v-model="meta.description" label="说明" placeholder="职责范围（可选）" />
          <div v-if="editing" class="switch-field">
            <span>状态</span>
            <BaseSwitch
              :model-value="meta.status === 'ACTIVE'"
              :disabled="Boolean(editing.isBuiltin)"
              label="角色启用状态"
              @change="(v: boolean) => (meta.status = v ? 'ACTIVE' : 'DISABLED')"
            />
            <em>{{ meta.status === 'ACTIVE' ? '启用' : '停用' }}</em>
          </div>
        </section>
        <p v-if="editing?.isBuiltin" class="hint">内置角色不可停用或删除，但可以调整权限。</p>
      </div>
      <template #footer>
        <BaseButton @click="metaOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="saving" @click="saveMeta">保存</BaseButton>
      </template>
    </BaseDrawer>

    <BaseDrawer v-model:open="permOpen" :title="`权限配置 · ${current?.name ?? ''}`" :width="900">
      <div class="perm">
        <div class="perm-head">
          <BaseInput v-model="filter" label="搜索权限" placeholder="输入中文名称、说明或权限码" />
          <span class="count">已选 <b>{{ selected.length }}</b> / {{ catalog.length }}</span>
        </div>
        <div class="perm-tools">
          <span class="muted">按功能模块分组，勾选后右侧可确认变更</span>
          <label class="switch"><input v-model="showCodes" type="checkbox" />显示权限码</label>
          <button type="button" class="link" @click="expandAll">展开全部</button>
          <button type="button" class="link" @click="collapseAll">收起全部</button>
          <button type="button" class="link danger" :disabled="selected.length === 0" @click="clearAll">清空</button>
        </div>
        <p v-if="permError" class="err" role="alert">{{ permError }}</p>
        <p v-if="permLoading" class="hint">加载中…</p>
        <p v-else-if="groups.length === 0" class="hint">没有匹配的权限，换个关键字试试。</p>
        <div v-else class="groups">
          <section v-for="group in groups" :key="group.key" class="group">
            <header @click="toggleCollapse(group.key)">
              <AppIcon :name="isCollapsed(group.key) ? 'chevronRight' : 'chevronDown'" :size="14" />
              <strong>{{ group.key }}</strong>
              <span class="gcount">{{ groupSelected(group.key) }}/{{ groupTotal(group.key) }}</span>
              <button type="button" class="link" @click.stop="toggleGroup(group.items)">
                {{ groupAllOn(group.items) ? '全不选' : '全选' }}
              </button>
            </header>
            <div v-if="!isCollapsed(group.key)" class="checks">
              <label
                v-for="p in group.items"
                :key="p.code"
                :class="['check', { on: has(p.code), diffAdd: isAdded(p.code), diffDel: isRemoved(p.code) }]"
              >
                <input type="checkbox" :checked="has(p.code)" @change="toggle(p.code)" />
                <span class="text">
                  <span class="name">{{ p.name }}</span>
                  <span v-if="p.description" class="desc">{{ p.description }}</span>
                </span>
                <code v-if="showCodes" class="code" :title="p.code">{{ p.code }}</code>
              </label>
            </div>
          </section>
        </div>
        <section v-if="!permLoading" class="diff">
          <strong>变更预览</strong>
          <div class="diff-row">
            <span class="add-label">新增 {{ added.length }}</span>
            <span v-if="added.length === 0" class="muted">—</span>
            <span v-else class="chips">
              <span v-for="code in added" :key="code" class="chip add" :title="code">{{ nameOf(code) }}</span>
            </span>
          </div>
          <div class="diff-row">
            <span class="del-label">移除 {{ removed.length }}</span>
            <span v-if="removed.length === 0" class="muted">—</span>
            <span v-else class="chips">
              <span v-for="code in removed" :key="code" class="chip del" :title="code">{{ nameOf(code) }}</span>
            </span>
          </div>
        </section>
      </div>
      <template #footer>
        <BaseButton @click="permOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="permSaving" :disabled="!dirty" @click="savePerms">
          确认保存
        </BaseButton>
      </template>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.page { width: 100%; }
.page-kicker { margin-bottom: 6px; color: var(--acc); font: 9.5px/1 var(--font-mono); letter-spacing: 0.18em; text-transform: uppercase; }
.head-actions { display: flex; align-items: center; gap: 8px; justify-content: flex-end; }
.toolbar { display: flex; align-items: center; gap: 12px; }
.total { color: var(--txt-3); font-size: 11.5px; font-family: var(--font-mono); }
.tag { padding: 2px 7px; border: 1px solid var(--line); border-radius: 999px; color: var(--txt-3); font-size: 10.5px; }
.tag.builtin { border-color: rgba(145, 168, 204, 0.4); color: #cdd8e8; background: rgba(145, 168, 204, 0.08); }
.ops { display: inline-flex; gap: 6px; }
.form { display: flex; flex-direction: column; gap: 16px; }
.form-sec {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 0 0 16px;
  border: 0;
  border-bottom: 1px solid var(--border-subtle);
  background: transparent;
}
.form-sec:last-of-type { padding-bottom: 0; border-bottom: 0; }
.fs-title { font-family: var(--font-mono); font-size: 9.5px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--txt-3); }
.grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.select-field { display: flex; flex-direction: column; gap: 5px; }
.select-field > span { color: var(--txt-2); font-size: 11.5px; }
.select-field select { height: 32px; padding: 0 10px; border: 1px solid var(--line); border-radius: 9px; background: rgba(0, 0, 0, 0.24); color: var(--txt); font-size: 12px; }
.hint { color: var(--txt-3); font-size: 11px; line-height: 1.65; }
.err { padding: 8px 12px; border: 1px solid rgba(255, 122, 113, 0.25); border-radius: 9px; background: var(--sev-bg); color: var(--sev); font-size: 11.5px; }
.perm { display: flex; flex-direction: column; gap: 12px; }
.perm-head { display: flex; align-items: flex-end; gap: 12px; }
.perm-head :deep(.ui-field) { flex: 1; }
.count { color: var(--txt-3); font-size: 11.5px; white-space: nowrap; }
.count b { color: var(--txt); font-family: var(--font-mono); font-weight: 500; }
.perm-tools { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; color: var(--txt-3); font-size: 11px; }
.perm-tools .muted { margin-right: auto; }
.switch { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
.switch input { accent-color: var(--acc); }
.link { padding: 0; border: 0; background: none; color: var(--acc); font-size: 11.5px; cursor: pointer; }
.link:disabled { color: var(--txt-3); cursor: not-allowed; }
.link.danger { color: var(--sev); }
.groups { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; align-items: start; }
.group { border: 1px solid var(--line); border-radius: 11px; overflow: hidden; background: rgba(255, 255, 255, 0.022); }
.group > header { display: flex; align-items: center; gap: 8px; padding: 9px 12px; cursor: pointer; user-select: none; }
.group > header:hover { background: rgba(255, 255, 255, 0.045); }
.group > header strong { font-size: 12px; font-weight: 600; color: var(--txt); }
.gcount { color: var(--txt-3); font: 11px var(--font-mono); }
.group > header .link { margin-left: auto; }
.checks { display: flex; flex-direction: column; gap: 1px; padding: 6px; border-top: 1px solid var(--line); }
.check { display: flex; align-items: flex-start; gap: 8px; padding: 6px 8px; border-radius: 6px; cursor: pointer; font-size: 12px; }
.check:hover { background: var(--raised); }
.check input { margin-top: 2px; accent-color: var(--acc); flex: none; }
.check .text { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.check .name { color: var(--txt); font-size: 12.5px; line-height: 1.4; }
.check .desc { color: var(--txt-3); font-size: 11.5px; line-height: 1.5; }
.check .code { margin-left: auto; flex: none; padding: 1px 6px; border: 1px solid var(--line); border-radius: 999px; color: var(--txt-3); font: 10.5px var(--font-mono); }
.check.on { background: var(--acc-12); }
.check.on .name { color: var(--txt-strong); }
.check.diffAdd { box-shadow: inset 2px 0 0 var(--ok); }
.check.diffDel { box-shadow: inset 2px 0 0 var(--sev); opacity: .65; }
.diff { display: flex; flex-direction: column; gap: 8px; padding: 12px; border: 1px solid var(--line); border-radius: 10px; background: var(--panel-2); font-size: 12px; }
.diff > strong { font-weight: 500; }
.diff-row { display: flex; gap: 10px; align-items: flex-start; }
.add-label { flex: none; width: 64px; color: var(--ok); }
.del-label { flex: none; width: 64px; color: var(--sev); }
.chips { display: flex; flex-wrap: wrap; gap: 4px; }
.chip { padding: 1px 8px; border-radius: 999px; font-size: 11.5px; line-height: 1.7; }
.chip.add { background: rgba(76, 175, 125, .12); color: var(--ok); }
.chip.del { background: var(--sev-bg); color: var(--sev); }
.muted { color: var(--txt-3); }
@media (max-width: 980px) { .groups { grid-template-columns: 1fr; } }
</style>
