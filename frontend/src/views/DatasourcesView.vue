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
  fetchSyncStates,
  syncDatasource,
  testDatasource,
} from '@/api/endpoints'
import type {
  DatasourceDto,
  SyncResultDto,
  SyncStateDto,
} from '@/api/types'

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

/* ---------- 增量同步 ---------- */
const syncOpen = ref(false)
const syncTarget = ref<DatasourceDto | null>(null)
const streamKey = ref('')
const syncStates = ref<SyncStateDto[]>([])
const syncResult = ref<SyncResultDto | null>(null)
const syncError = ref('')
const syncing = ref(false)

async function openSync(row: DatasourceDto): Promise<void> {
  syncTarget.value = row
  streamKey.value = ''
  syncResult.value = null
  syncError.value = ''
  syncOpen.value = true
  await reloadStates()
}

async function reloadStates(): Promise<void> {
  if (!syncTarget.value) return
  try {
    syncStates.value = await fetchSyncStates(syncTarget.value.datasourceId)
  } catch (e) {
    syncError.value = message(e, '同步水位加载失败')
  }
}

async function runSync(): Promise<void> {
  if (!syncTarget.value) return
  syncing.value = true
  syncError.value = ''
  syncResult.value = null
  try {
    syncResult.value = await syncDatasource(
      syncTarget.value.datasourceId,
      streamKey.value || undefined,
    )
    await reloadStates()
    await load()
  } catch (e) {
    syncError.value = message(e, '同步失败')
  } finally {
    syncing.value = false
  }
}

/* ---------- 删除 ---------- */
async function remove(row: DatasourceDto): Promise<void> {
  if (!window.confirm(`确认删除数据源「${row.name}」？`)) return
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
    <template #actions>
      <BaseButton type="primary" @click="openCreate">新建数据源</BaseButton>
    </template>
    <template #filters>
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
              { label: '同步', onClick: () => openSync(row as DatasourceDto) },
              { label: '删除', danger: true, onClick: () => remove(row as DatasourceDto) },
            ]"
          />
        </div>
      </template>
      <template #empty>
        <EmptyState text="暂无数据源，点击右上角新建" />
      </template>
    </BaseTable>

    <DatasourceConfigModal
      v-model:open="formOpen"
      :editing="editing"
      @saved="onConfigSaved"
    />

    <!-- 增量同步 -->
    <BaseDrawer v-model:open="syncOpen" :title="`增量同步 · ${syncTarget?.name ?? ''}`" :width="560">
      <div class="form">
        <BaseInput v-model="streamKey" label="stream_key（可空，默认 default）" placeholder="如：orders" />
        <div class="sync-actions">
          <BaseButton type="primary" :loading="syncing" @click="runSync">执行一次同步</BaseButton>
          <BaseButton :loading="syncing" @click="reloadStates">刷新水位</BaseButton>
        </div>
        <p v-if="syncError" class="err" role="alert">{{ syncError }}</p>
        <div v-if="syncResult" class="result">
          <p><span class="label">模式</span>{{ labelOf(SYNC_MODE_LABELS, syncResult.mode) }} · 本页 {{ syncResult.rowsSampled }} 行 · 耗时 {{ syncResult.durationMs }}ms</p>
          <p><span class="label">是否推进</span>{{ syncResult.advanced ? '是' : '否' }} · 内容变化 {{ syncResult.changed ? '是' : '否' }}</p>
          <p><span class="label">游标</span><code>{{ JSON.stringify(syncResult.nextCursor) }}</code></p>
        </div>
        <h4 class="sub">当前水位</h4>
        <p v-if="syncStates.length === 0" class="hint">暂无水位记录（首次同步后生成）</p>
        <div v-for="st in syncStates" :key="st.streamKey" class="state-row">
          <div><b>{{ st.streamKey }}</b> · rev {{ st.revision }}</div>
          <div class="mono">cursor: {{ JSON.stringify(st.cursorJson.cursor ?? {}) }}</div>
          <div class="mono">last_success_at: {{ fmt(st.lastSuccessAt) }}</div>
        </div>
      </div>
    </BaseDrawer>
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
.sync-actions {
  display: flex;
  gap: 8px;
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
