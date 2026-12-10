<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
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
  createOrg,
  deleteOrg,
  fetchOrgs,
  updateOrg,
  type AdminRow,
} from '@/api/endpoints'

const toast = useToastStore()

const orgs = ref<AdminRow[]>([])
const loading = ref(false)
const error = ref('')

const columns: TableColumn[] = [
  { key: 'name', title: '组织' },
  { key: 'code', title: '编码', width: '200px', mono: true },
  { key: 'orgLevel', title: '层级', width: '70px', align: 'center' },
  { key: 'userCount', title: '成员', width: '70px', align: 'right' },
  { key: 'status', title: '状态', width: '96px' },
  { key: 'actions', title: '操作', width: '240px' },
]

const message = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback)

/** 后端按 org_path 排序返回扁平列表；前端按 parent_id 还原树并计算缩进。 */
const tree = computed(() => {
  const byParent = new Map<string, AdminRow[]>()
  for (const o of orgs.value) {
    const key = o.parentId == null ? 'root' : String(o.parentId)
    const list = byParent.get(key) ?? []
    list.push(o)
    byParent.set(key, list)
  }
  const out: Array<{ row: AdminRow; depth: number }> = []
  const walk = (parent: string, depth: number): void => {
    for (const row of byParent.get(parent) ?? []) {
      out.push({ row, depth })
      walk(String(row.orgId), depth + 1)
    }
  }
  walk('root', 0)
  return out
})
const flatRows = computed(() => tree.value.map((n) => ({ ...n.row, __depth: n.depth })))

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    orgs.value = await fetchOrgs()
  } catch (e) {
    error.value = message(e, '组织列表加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(load)

/* ---------- 新建 / 编辑 ---------- */
const open = ref(false)
const saving = ref(false)
const editing = ref<AdminRow | null>(null)
const form = reactive({ code: '', name: '', parentId: '', status: 'ACTIVE' })

const parentOptions = computed(() =>
  orgs.value.filter((o) => String(o.orgId) !== String(editing.value?.orgId ?? '')),
)

function beginCreate(parent?: AdminRow): void {
  editing.value = null
  Object.assign(form, {
    code: '', name: '',
    parentId: parent ? String(parent.orgId) : '',
    status: 'ACTIVE',
  })
  open.value = true
}

function beginEdit(row: AdminRow): void {
  editing.value = row
  Object.assign(form, {
    code: String(row.code ?? ''),
    name: String(row.name ?? ''),
    parentId: row.parentId == null ? '' : String(row.parentId),
    status: String(row.status ?? 'ACTIVE'),
  })
  open.value = true
}

async function save(): Promise<void> {
  if (!form.name.trim()) {
    toast.error('请填写组织名称')
    return
  }
  if (!editing.value && !form.code.trim()) {
    toast.error('请填写组织编码')
    return
  }
  saving.value = true
  try {
    if (editing.value) {
      await updateOrg(Number(editing.value.orgId), {
        name: form.name.trim(),
        status: form.status,
      })
      toast.success('组织已更新')
    } else {
      await createOrg({
        code: form.code.trim(),
        name: form.name.trim(),
        parentId: form.parentId ? Number(form.parentId) : null,
      })
      toast.success('组织已创建')
    }
    open.value = false
    await load()
  } catch (e) {
    toast.error(message(e, '保存失败'))
  } finally {
    saving.value = false
  }
}

async function remove(row: AdminRow): Promise<void> {
  if (!window.confirm(`删除组织「${row.name}」？存在子组织或成员时后端会拒绝。`)) return
  try {
    await deleteOrg(Number(row.orgId))
    toast.success('组织已删除')
    await load()
  } catch (e) {
    toast.error(message(e, '删除失败'))
  }
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <p class="page-kicker">系统配置 · 组织树</p>
        <h1 class="page-title">组织管理</h1>
              </div>
      <div class="head-actions">
        <BaseButton @click="load">刷新</BaseButton>
        <BaseButton type="primary" @click="beginCreate()">新建根组织</BaseButton>
      </div>
    </header>

    <div class="toolbar">
      <span class="total">共 {{ orgs.length }} 个组织</span>
    </div>

    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable v-else :columns="columns" :rows="flatRows" :loading="loading" row-key="orgId">
      <template #cell-name="{ row }">
        <span :style="{ paddingLeft: `${Number((row as AdminRow).__depth) * 18}px` }">
          <span v-if="Number((row as AdminRow).__depth) > 0" class="branch">└</span>
          {{ (row as AdminRow).name }}
        </span>
      </template>
      <template #cell-status="{ value }">
        <StatusTag :tone="value === 'ACTIVE' ? 'ok' : 'neutral'" :text="labelOf(COMMON_STATUS_LABELS, value)" />
      </template>
      <template #cell-actions="{ row }">
        <span class="ops">
          <BaseButton @click.stop="beginCreate(row as AdminRow)">新增子组织</BaseButton>
          <BaseButton @click.stop="beginEdit(row as AdminRow)">编辑</BaseButton>
          <MoreActions
            :actions="[
              { label: '删除', danger: true, onClick: () => remove(row as AdminRow) },
            ]"
          />
        </span>
      </template>
    </BaseTable>

    <BaseDrawer v-model:open="open" :title="editing ? '编辑组织' : '新建组织'" :width="560">
      <div class="form">
        <section class="form-sec">
          <div class="fs-title">归属</div>
          <label class="select-field">
            <span>上级组织</span>
            <select v-model="form.parentId" :disabled="!!editing">
              <option value="">（根组织）</option>
              <option v-for="o in parentOptions" :key="String(o.orgId)" :value="String(o.orgId)">
                {{ '　'.repeat(Math.max(0, Number(o.orgLevel) - 1)) }}{{ o.name }}
              </option>
            </select>
          </label>
        </section>
        <section class="form-sec">
          <div class="fs-title">信息</div>
          <div class="grid-2">
            <BaseInput v-model="form.name" label="组织名称" placeholder="如：运维中心" />
            <BaseInput
              v-model="form.code"
              label="组织编码"
              placeholder="唯一编码，如：ops_center"
              :disabled="!!editing"
            />
          </div>
          <div v-if="editing" class="switch-field">
            <span>状态</span>
            <BaseSwitch
              :model-value="form.status === 'ACTIVE'"
              label="组织启用状态"
              @change="(v: boolean) => (form.status = v ? 'ACTIVE' : 'DISABLED')"
            />
            <em>{{ form.status === 'ACTIVE' ? '启用' : '停用' }}</em>
          </div>
        </section>
        <p class="hint">组织编码与上级组织创建后不可修改，避免破坏物化路径与既有数据范围。</p>
      </div>
      <template #footer>
        <BaseButton @click="open = false">取消</BaseButton>
        <BaseButton type="primary" :loading="saving" @click="save">保存</BaseButton>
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
.branch { color: var(--txt-3); margin-right: 6px; }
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
</style>
