<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseSwitch from '@/components/ui/BaseSwitch.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import {
  fetchMenuCatalog,
  fetchMenus,
  updateMenu,
  type AdminRow,
} from '@/api/endpoints'

const toast = useToastStore()

const rows = ref<AdminRow[]>([])
const catalog = ref<AdminRow[]>([])
const loading = ref(false)
const toggling = ref('')
const error = ref('')

const groupNames: Record<string, string> = {
  dialogue: '对话',
  runtime: '业务运行',
  system: '系统配置',
  general: '通用配置',
  business: '业务配置',
}

const columns: TableColumn[] = [
  { key: 'label', title: '菜单名称', width: '170px' },
  { key: 'groupCode', title: '分组', width: '110px' },
  { key: 'route', title: '路由', width: '230px', mono: true },
  { key: 'requiredPermission', title: '所需权限码', width: '180px', mono: true },
  { key: 'sortOrder', title: '排序', width: '70px', align: 'right' },
  { key: 'visible', title: '可见', width: '90px' },
  { key: 'actions', title: '操作', width: '100px' },
]

const message = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback)
const sorted = computed(() =>
  [...rows.value].sort((a, b) => {
    const ga = String(a.groupCode)
    const gb = String(b.groupCode)
    if (ga !== gb) return ga.localeCompare(gb)
    return Number(a.sortOrder) - Number(b.sortOrder)
  }),
)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [m, c] = await Promise.all([fetchMenus(), fetchMenuCatalog()])
    rows.value = m
    catalog.value = c
  } catch (e) {
    error.value = message(e, '菜单加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(load)

const open = ref(false)
const saving = ref(false)
const editing = ref<AdminRow | null>(null)
const form = reactive({
  label: '',
  sortOrder: '100',
  requiredPermission: '',
  visible: true,
})

function beginEdit(row: AdminRow): void {
  editing.value = row
  Object.assign(form, {
    label: String(row.label ?? ''),
    sortOrder: String(row.sortOrder ?? 100),
    requiredPermission: String(row.requiredPermission ?? ''),
    visible: Boolean(row.visible),
  })
  open.value = true
}

async function save(): Promise<void> {
  if (!editing.value) return
  saving.value = true
  try {
    await updateMenu(Number(editing.value.menuId), {
      label: form.label.trim(),
      sortOrder: Number(form.sortOrder) || 0,
      requiredPermission: form.requiredPermission || null,
      visible: form.visible,
      expectedRevision: Number(editing.value.revision ?? 1),
      touchPermission: true,
    })
    toast.success('菜单已更新，刷新页面后侧边栏生效')
    open.value = false
    await load()
  } catch (e) {
    toast.error(message(e, '保存失败'))
  } finally {
    saving.value = false
  }
}

async function toggleVisible(row: AdminRow, next = !row.visible): Promise<void> {
  const key = `menu:${String(row.menuId)}`
  toggling.value = key
  try {
    await updateMenu(Number(row.menuId), {
      visible: next,
      expectedRevision: Number(row.revision ?? 1),
    })
    toast.success(`「${row.label}」已${next ? '显示' : '隐藏'}`)
    await load()
  } catch (e) {
    toast.error(message(e, '切换失败'))
  } finally {
    if (toggling.value === key) toggling.value = ''
  }
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <p class="page-kicker">系统配置 · 导航注册</p>
        <h1 class="page-title">菜单管理</h1>
              </div>
      <div class="head-actions">
        <BaseButton @click="load">刷新</BaseButton>
      </div>
    </header>

    <section class="note">
      <span class="note-label">约束</span>
      <p><strong>菜单不能在此新增。</strong>菜单必须对应真实存在的路由与页面；新增页面需在前端注册路由后同步登记后端 <code>MENU_REGISTRY</code>，避免管理端造出不可达入口。</p>
    </section>

    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable v-else :columns="columns" :rows="sorted" :loading="loading" row-key="menuId">
      <template #cell-groupCode="{ value }">{{ groupNames[String(value)] ?? value }}</template>
      <template #cell-visible="{ row }">
        <span class="toggle-cell" :class="{ 'is-off': !(row as AdminRow).visible }">
          <BaseSwitch
            size="sm"
            :model-value="Boolean((row as AdminRow).visible)"
            :loading="toggling === `menu:${String((row as AdminRow).menuId)}`"
            :label="`菜单 ${String((row as AdminRow).label ?? '')} 显示状态`"
            @change="(v: boolean) => toggleVisible(row as AdminRow, v)"
          />
          <span>{{ (row as AdminRow).visible ? '可见' : '隐藏' }}</span>
        </span>
      </template>
      <template #cell-requiredPermission="{ value }">
        <code v-if="value">{{ value }}</code><span v-else class="muted">登录即可见</span>
      </template>
      <template #cell-actions="{ row }">
        <span class="ops">
          <BaseButton @click.stop="beginEdit(row as AdminRow)">编辑</BaseButton>
        </span>
      </template>
    </BaseTable>

    <BaseDrawer v-model:open="open" :title="`编辑菜单 · ${editing?.label ?? ''}`" :width="580">
      <div class="form">
        <section class="form-sec">
          <div class="fs-title">显示</div>
          <div class="grid-2">
            <BaseInput v-model="form.label" label="菜单名称" />
            <BaseInput v-model="form.sortOrder" label="排序（数字越小越靠前）" />
          </div>
        </section>
        <section class="form-sec">
          <div class="fs-title">访问控制</div>
          <label class="select-field">
            <span>所需权限码</span>
            <select v-model="form.requiredPermission">
              <option value="">登录即可见</option>
              <option v-for="p in catalog" :key="String(p.code)" :value="String(p.code)" :title="String(p.code)">
                {{ p.name }}
              </option>
            </select>
          </label>
          <div class="switch-field">
            <span>侧边栏</span>
            <BaseSwitch
              :model-value="form.visible"
              label="在侧边栏显示"
              @change="(v: boolean) => (form.visible = v)"
            />
            <em>{{ form.visible ? '显示' : '隐藏' }}</em>
          </div>
        </section>
        <p class="hint">路由与图标由代码注册，不能在此修改。用户权限变化后刷新页面即可看到最新导航。</p>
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
.note {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 12px 14px;
  border-radius: 12px;
  border: 1px solid rgba(226, 163, 54, 0.22);
  background: rgba(226, 163, 54, 0.055);
  font-size: 11.5px;
  line-height: 1.65;
}
.note-label {
  flex: none;
  padding: 1px 7px;
  border-radius: 5px;
  border: 1px solid rgba(226, 163, 54, 0.3);
  font-family: var(--font-mono);
  font-size: 9px;
  letter-spacing: 0.1em;
  color: #efb95f;
}
.note strong { font-weight: 620; color: var(--txt); }
.note p { color: var(--txt-2); flex: 1; min-width: 260px; margin: 0; }
.note code { font: 10.5px var(--font-mono); color: #efb95f; }
.muted { color: var(--txt-3); font-size: 11.5px; }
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
.check { display: flex; align-items: center; gap: 8px; font-size: 11.5px; color: var(--txt-2); }
.check input { accent-color: var(--acc); }
.hint { color: var(--txt-3); font-size: 11px; line-height: 1.65; }
@media (max-width: 720px) { .grid-2 { grid-template-columns: 1fr; } }
</style>
