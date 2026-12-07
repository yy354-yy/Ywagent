<script setup lang="ts">
/* 我的长期偏好（原「对话管理」页，已并入「智能体配置」）。
 * 长期记忆只保存用户显式设置的偏好，不向量化历史对话；
 * 仅在会话生效策略开启「长期记忆」时随上下文装载。 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import {
  deletePreference,
  fetchPreferences,
  savePreference,
  type AdminRow,
} from '@/api/endpoints'
import type { UserPreferenceDto } from '@/api/types'

const toast = useToastStore()
const prefs = ref<UserPreferenceDto[]>([])
const loading = ref(false)
const error = ref('')
const drawerOpen = ref(false)
const saving = ref(false)
const form = reactive({ key: '', value: '{}', revision: 0, editing: false })

const columns: TableColumn[] = [
  { key: 'key', title: '偏好键', width: '200px', mono: true },
  { key: 'preview', title: '值', mono: true },
  { key: 'revision', title: '修订', width: '80px' },
  { key: 'updatedAt', title: '更新时间', width: '190px', mono: true },
  { key: 'actions', title: '操作', width: '150px' },
]

const rows = computed<AdminRow[]>(() =>
  prefs.value.map((p) => ({
    key: p.key,
    preview: JSON.stringify(p.value),
    revision: p.revision,
    updatedAt: p.updated_at ?? '',
    raw: p,
  })),
)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    prefs.value = await fetchPreferences()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '长期偏好加载失败'
  } finally {
    loading.value = false
  }
}

function open(row?: AdminRow): void {
  const raw = row?.raw as UserPreferenceDto | undefined
  form.key = raw?.key ?? ''
  form.value = raw ? JSON.stringify(raw.value, null, 2) : '{}'
  form.revision = raw?.revision ?? 0
  form.editing = Boolean(raw)
  drawerOpen.value = true
}

async function submit(): Promise<void> {
  const key = form.key.trim()
  if (!key) {
    error.value = '请填写偏好键'
    return
  }
  let value: unknown
  try {
    value = JSON.parse(form.value || '{}')
  } catch {
    error.value = '偏好值不是合法 JSON'
    return
  }
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    error.value = '偏好值必须是 JSON 对象'
    return
  }
  saving.value = true
  error.value = ''
  try {
    await savePreference(key, {
      value: value as Record<string, unknown>,
      expected_revision: form.editing ? form.revision : null,
    })
    drawerOpen.value = false
    toast.success('长期偏好已保存；长期记忆开启时下轮会话生效')
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '长期偏好保存失败'
  } finally {
    saving.value = false
  }
}

async function remove(row: AdminRow): Promise<void> {
  const raw = row.raw as UserPreferenceDto | undefined
  if (!raw) return
  if (!window.confirm(`删除偏好 ${raw.key}？删除后不再随会话装载。`)) return
  error.value = ''
  try {
    await deletePreference(raw.key, raw.revision)
    toast.success(`偏好 ${raw.key} 已删除`)
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '长期偏好删除失败'
  }
}

onMounted(load)
</script>

<template>
  <section class="card">
    <header class="card-head">
      <div>
        <h3 class="card-title">我的长期偏好</h3>
        <p class="hint">
          长期记忆只保存你显式设置的偏好，不向量化历史对话。仅在会话生效策略开启
          「长期记忆」时随上下文装载；删除后立即停止装载。
        </p>
      </div>
      <BaseButton @click="open()">新增偏好</BaseButton>
    </header>
    <ErrorState v-if="error && !prefs.length" :text="error" @retry="load" />
    <p v-else-if="error" class="err" role="alert">{{ error }}</p>
    <BaseTable :columns="columns" :rows="rows" :loading="loading" row-key="key">
      <template #cell-preview="{ row }">
        <span class="pref-preview">{{ String((row as AdminRow).preview ?? '{}') }}</span>
      </template>
      <template #cell-actions="{ row }">
        <div class="row-actions">
          <BaseButton @click="open(row as AdminRow)">编辑</BaseButton>
          <BaseButton @click="remove(row as AdminRow)">删除</BaseButton>
        </div>
      </template>
      <template #empty>
        <EmptyState text="尚未设置长期偏好；新增后仅在长期记忆开启时生效" />
      </template>
    </BaseTable>

    <BaseDrawer v-model:open="drawerOpen" title="长期偏好" :width="560">
      <label class="field">
        <span class="label">偏好键</span>
        <input v-model="form.key" :disabled="form.editing" placeholder="如 response_style" />
      </label>
      <label class="field pref-field">
        <span class="label">偏好值（JSON 对象）</span>
        <textarea v-model="form.value" rows="10" spellcheck="false" />
      </label>
      <p class="hint">
        值必须是 JSON 对象，例如 {"tone": "concise"}。偏好键创建后不可改名，可删除后重建。
      </p>
      <p v-if="error" class="err" role="alert">{{ error }}</p>
      <template #footer>
        <BaseButton @click="drawerOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="saving" @click="submit">保存</BaseButton>
      </template>
    </BaseDrawer>
  </section>
</template>

<style scoped>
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
.field { display: flex; flex-direction: column; gap: 6px; }
.field .label { font-size: 12px; color: var(--txt-2); }
.field input,
.field textarea {
  padding: 0 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--panel-2);
  color: var(--txt);
  font: 12.5px/1.5 var(--font-ui);
}
.field input { height: 32px; }
.field textarea { padding: 8px; font-family: var(--font-mono); resize: vertical; }
.pref-field { margin-top: 12px; }
.pref-preview { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row-actions { display: flex; gap: 6px; }
.err { color: var(--sev); font-size: 12px; }
</style>
