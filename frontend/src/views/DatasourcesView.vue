<script setup lang="ts">
/* M3-01 数据源管理：列表 / 新建编辑 / 连通性测试 / 增量同步（复合游标水位）
 * 后端：core/api/v1/datasources.py；同步契约见 DataSourceService.sync_incremental */
import { onMounted, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import MoreActions from '@/components/ui/MoreActions.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { COMMON_STATUS_LABELS, SYNC_MODE_LABELS, TEST_RESULT_LABELS, labelOf } from '@/utils/labels'
import DatasourceConfigModal from '@/components/datasource/DatasourceConfigModal.vue'
import DataSourceTabs from '@/components/datasource/DataSourceTabs.vue'
import {
  deleteDatasource,
  fetchDatasources,
  testDatasource,
} from '@/api/endpoints'
import type {
  DatasourceDto,
} from '@/api/types'

import { useActionConfirm } from '@/composables/useActionConfirm'

const ask = useActionConfirm()

const items = ref<DatasourceDto[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 10
const loading = ref(false)
const error = ref('')
const toast = useToastStore()
const actingId = ref<number | null>(null)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const res = await fetchDatasources(page.value, pageSize)
    items.value = res.items
    total.value = res.total
  } catch (e) {
    error.value = e instanceof Error ? e.message : '数据源加载失败'
  } finally {
    loading.value = false
  }
}
onMounted(load)

function message(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

/* ---------- 新建 / 编辑 ---------- */
const formOpen = ref(false)
const editing = ref<DatasourceDto | null>(null)

function openCreate(): void {
  editing.value = null
  formOpen.value = true
}

function openEdit(row: DatasourceDto): void {
  editing.value = row
  formOpen.value = true
}

async function onConfigSaved(text: string): Promise<void> {
  toast.success(text)
  await load()
}

/* ---------- 测试 ---------- */
async function runTest(row: DatasourceDto): Promise<void> {
  actingId.value = row.datasourceId
  try {
    await testDatasource(row.datasourceId)
    toast.success(`连接测试通过：${row.name}`)
    await load()
  } catch (e) {
    toast.error(`连接测试失败：${message(e, '目标不可达或不被允许')}`)
  } finally {
    actingId.value = null
  }
}

const streamKey = ref('')

/* ---------- 删除 ---------- */
async function remove(row: DatasourceDto): Promise<void> {
  if (!(await ask(`删除数据源「${row.name}」？`, '', '删除数据源', true))) return
  actingId.value = row.datasourceId
  try {
    await deleteDatasource(row.datasourceId)
    toast.success('数据源已删除')
    await load()
  } catch (e) {
    toast.error(`删除失败：${message(e, '操作失败')}`)
  } finally {
    actingId.value = null
  }
}

const columns: TableColumn[] = [
  { key: 'name', title: '名称', width: '180px' },
  { key: 'type', title: '类型', width: '80px', mono: true },
  { key: 'status', title: '状态', width: '90px' },
  { key: 'lastTestResult', title: '最近测试', width: '100px' },
  { key: 'lastTestAt', title: '测试时间', width: '170px', mono: true },
  { key: 'actions', title: '操作', width: '180px' },
]

function tone(status: string): 'ok' | 'neutral' {
  return status === 'ACTIVE' ? 'ok' : 'neutral'
}

function fmt(value: string | null): string {
  return value ? value.replace('T', ' ').slice(0, 19) : '—'
}
</script>

<template>
  <ListPageTemplate
    v-model:page="page"
    title="数据源管理"
    :total="total"
    :page-size="pageSize"
    :loading="loading"
    @update:page="load"
  >
    <template #filters>
      <BaseButton type="primary" @click="openCreate">新建数据源</BaseButton>
      <BaseButton @click="load">刷新</BaseButton>
    </template>

    <DataSourceTabs active="db" />

    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable v-else :columns="columns" :rows="items" row-key="datasourceId" :loading="loading">
      <template #cell-status="{ value }">
        <StatusTag :tone="tone(String(value))" :text="labelOf(COMMON_STATUS_LABELS, value)" />
      </template>
      <template #cell-lastTestResult="{ value }">
        <StatusTag
          :tone="value === 'OK' ? 'ok' : value === 'FAILED' ? 'critical' : 'neutral'"
          :text="value ? labelOf(TEST_RESULT_LABELS, value) : '—'"
        />
      </template>
      <template #cell-lastTestAt="{ value }">
        <span class="mono">{{ fmt(value as string | null) }}</span>
      </template>
      <template #cell-actions="{ row }">
        <div class="row-actions">
          <BaseButton
            :loading="actingId === (row as DatasourceDto).datasourceId"
            @click="runTest(row as DatasourceDto)"
          >
            测试
          </BaseButton>
          <BaseButton @click="openEdit(row as DatasourceDto)">编辑</BaseButton>
          <MoreActions
            :actions="[
              { label: '删除', danger: true, onClick: () => remove(row as DatasourceDto) },
            ]"
          />
        </div>
      </template>
      <template #empty>
        <EmptyState text="暂无数据源，点击上方「新建数据源」创建" />
      </template>
    </BaseTable>

    <DatasourceConfigModal
      v-model:open="formOpen"
      :editing="editing"
      @saved="onConfigSaved"
    />
  </ListPageTemplate>
</template>

<style scoped>
.row-actions {
  display: flex;
  gap: 6px;
  flex-wrap: nowrap;
}
.form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.form-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.label {
  font-size: 12px;
  color: var(--txt-2);
  margin-right: 6px;
}
.field select,
.field textarea {
  padding: 6px 8px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--txt);
  font-size: 12.5px;
}
.field textarea {
  font-family: var(--font-mono);
  line-height: 1.5;
  resize: vertical;
}
.hint {
  font-size: 12px;
  color: var(--txt-3);
  line-height: 1.6;
}
.err {
  font-size: 12px;
  color: var(--sev);
}
.json {
  max-height: 60vh;
  overflow: auto;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--panel-2);
  font: 12px/1.55 var(--font-mono);
  color: var(--txt-2);
  white-space: pre-wrap;
}
.result {
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12.5px;
}
.result code {
  font-family: var(--font-mono);
  color: var(--txt-2);
}
.sub {
  margin-top: 8px;
  font-size: 13px;
  color: var(--txt);
}
.state-row {
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 8px;
  font-size: 12px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  color: var(--txt-2);
}
</style>
