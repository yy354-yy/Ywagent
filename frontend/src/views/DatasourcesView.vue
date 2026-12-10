<script setup lang="ts">
/* M3-01 数据源管理：列表 / 新建编辑 / 连通性测试 / 增量同步（复合游标水位）
 * 后端：core/api/v1/datasources.py；同步契约见 DataSourceService.sync_incremental */
import { computed, onMounted, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { COMMON_STATUS_LABELS, SYNC_MODE_LABELS, TEST_RESULT_LABELS, labelOf } from '@/utils/labels'
import DatasourceConfigModal from '@/components/datasource/DatasourceConfigModal.vue'
import {
  deleteDatasource,
  fetchDatasources,
  fetchSyncStates,
  syncDatasource,
  testDatasource,
  updateDatasource,
} from '@/api/endpoints'
import { ApiClientError } from '@/api/client'
import type {
  DatasourceDto,
  SyncResultDto,
  SyncStateDto,
} from '@/api/types'

const items = ref<DatasourceDto[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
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
/* 同步配置：后端只从 params_json.sync 读取（table / cursor_fields / page_size），
 * 抽屉里必须能补齐并保存，否则 TABLE 数据源会报
 * COMMON-0422 params_json.sync.table required。 */
const syncTable = ref('')
const syncCursorFields = ref('updated_at,id')
const syncPageSize = ref('200')
const syncPrefix = ref('')
const syncStates = ref<SyncStateDto[]>([])
const syncResult = ref<SyncResultDto | null>(null)
const syncError = ref('')
const syncing = ref(false)

/** params_json 经客户端 snake→camel 映射，两种写法都要兼容 */
function syncCfgOf(row: DatasourceDto | null): Record<string, unknown> {
  const params = (row?.paramsJson ?? {}) as Record<string, unknown>
  return (params.sync ?? {}) as Record<string, unknown>
}

function cursorFieldsOf(cfg: Record<string, unknown>): string[] {
  const value = cfg.cursorFields ?? cfg.cursor_fields
  return Array.isArray(value) ? value.map((item) => String(item)) : []
}

function pageSizeOf(cfg: Record<string, unknown>): number {
  const value = Number(cfg.pageSize ?? cfg.page_size ?? 200)
  return Number.isFinite(value) && value > 0 ? value : 200
}

/* 表同步只支持这三种驱动（后端 SYNC_SUPPORTED_DRIVERS），达梦等驱动点了必然 501 */
const SYNC_DRIVERS = ['postgresql', 'kingbase', 'mysql']
const syncUnsupported = computed(() => {
  const row = syncTarget.value
  if (!row || row.type !== 'TABLE') return ''
  const driver = String((row.paramsJson as Record<string, unknown> | undefined)?.driver ?? 'postgresql').toLowerCase()
  return SYNC_DRIVERS.includes(driver) ? '' : driver
})

async function openSync(row: DatasourceDto): Promise<void> {
  syncTarget.value = row
  streamKey.value = ''
  syncResult.value = null
  syncError.value = ''
  const cfg = syncCfgOf(row)
  syncTable.value = String(cfg.table ?? '')
  syncPrefix.value = String(cfg.prefix ?? '')
  syncCursorFields.value = row.type === 'OBJECT'
    ? 'last_modified,name'
    : (cursorFieldsOf(cfg).join(',') || 'updated_at,id')
  syncPageSize.value = String(pageSizeOf(cfg))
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

function syncErrorMessage(e: unknown, fallback: string): string {
  if (e instanceof ApiClientError) {
    const field = String(e.details?.field ?? '')
    if (e.code === 'COMMON-0422') {
      if (field === 'params_json.sync.table') return '请先填写要同步的表（如 public.orders），再执行同步'
      if (field === 'params_json.sync.cursor_fields') return '游标字段不合法：最多两个，形如 updated_at,id'
      if (field === 'params_json.sync.page_size') return '每页行数超出允许范围（1~1000）'
      if (field === 'params_json.sync.url') return '该接口数据源缺少 url，请先在“编辑”里补全接口地址'
      if (field === 'params_json.bucket') return '该对象存储数据源缺少 bucket，请先在“编辑”里补全存储桶'
    }
    if (e.code === 'COMMON-0501' && String(e.details?.reason ?? '') === 'sync_driver_not_supported') {
      return '该数据库驱动暂不支持增量同步（目前支持 PostgreSQL / 金仓 / MySQL）'
    }
    if (e.code === 'COMMON-0423') return '数据源已被其他人修改，请关闭后重新打开再试'
  }
  return message(e, fallback)
}

async function runSync(): Promise<void> {
  const row = syncTarget.value
  if (!row || syncing.value) return
  const isTable = row.type === 'TABLE'
  const isObject = row.type === 'OBJECT'
  const table = syncTable.value.trim()
  if (isTable && !table) {
    syncError.value = '请先填写要同步的表（如 public.orders），再执行同步'
    return
  }
  syncError.value = ''
  syncResult.value = null
  syncing.value = true
  try {
    /* 同步配置有变化时先落库：后端 sync 只认 params_json.sync */
    const current = syncCfgOf(row)
    const fields = isObject
      ? ['last_modified', 'name']
      : syncCursorFields.value.split(',').map((s) => s.trim()).filter(Boolean)
    const prefix = syncPrefix.value.trim()
    const page = Number(syncPageSize.value)
    const nextPage = Number.isFinite(page) && page > 0 ? page : 200
    const changed = isTable
      ? (String(current.table ?? '') !== table
        || cursorFieldsOf(current).join() !== fields.join()
        || pageSizeOf(current) !== nextPage)
      : isObject
        ? (String(current.prefix ?? '') !== prefix
          || pageSizeOf(current) !== nextPage
          || cursorFieldsOf(current).join() !== fields.join())
        : (cursorFieldsOf(current).join() !== fields.join() || pageSizeOf(current) !== nextPage)
    if (changed) {
      const sync: Record<string, unknown> = {
        ...current,
        ...(isTable ? { table } : {}),
        cursorFields: fields,
        pageSize: nextPage,
      }
      if (isObject) {
        if (prefix) sync.prefix = prefix
        else delete sync.prefix
      }
      const saved = await updateDatasource(row.datasourceId, {
        paramsJson: { ...(row.paramsJson ?? {}), sync },
        expectedRevision: row.revision,
      })
      syncTarget.value = saved
      const at = items.value.findIndex((item) => item.datasourceId === saved.datasourceId)
      if (at >= 0) items.value[at] = saved
    }
    syncResult.value = await syncDatasource(row.datasourceId, streamKey.value || undefined)
    await reloadStates()
    await load()
  } catch (e) {
    syncError.value = syncErrorMessage(e, '同步失败')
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
  { key: 'actions', title: '操作', width: '290px' },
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
    title="数据库管理"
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
          <BaseButton @click="openSync(row as DatasourceDto)">同步</BaseButton>
          <BaseButton @click="openEdit(row as DatasourceDto)">编辑</BaseButton>
          <BaseButton type="danger" @click="remove(row as DatasourceDto)">删除</BaseButton>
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
        <p v-if="syncUnsupported" class="hint" role="status">
          当前数据库驱动（{{ syncUnsupported }}）暂不支持增量同步；表同步目前支持 PostgreSQL / 金仓 / MySQL。
          该数据源仍可用于连通性测试、自主查询与 SQL 模板。
        </p>
        <template v-else>
        <BaseInput
          v-if="syncTarget?.type === 'TABLE'"
          v-model="syncTable"
          label="同步表（必填，可写 schema.table）"
          placeholder="如：public.orders"
        />
        <BaseInput
          v-if="syncTarget?.type === 'OBJECT'"
          v-model="syncPrefix"
          label="对象前缀（可空，用于限定目录）"
          placeholder="如：incoming/2026-12/"
        />
        <p v-if="syncTarget?.type === 'TABLE'" class="hint">
          后端按 (游标字段) &gt; (上次值) 增量拉取；首次填写后会在执行同步时自动保存到数据源。
        </p>
        <p v-else-if="syncTarget?.type === 'OBJECT'" class="hint">
          对象存储按「最后修改时间 + 文件名」推进游标，无需填写表名；本页展示的是新增或变更的对象清单。
        </p>
        <p v-else class="hint">
          接口地址取自数据源配置中的 url；游标字段会作为同名查询参数，并附带 limit=每页行数。
        </p>
        <div class="form-row">
          <BaseInput
            v-if="syncTarget?.type !== 'OBJECT'"
            v-model="syncCursorFields"
            label="游标字段（最多两个，逗号分隔）"
            placeholder="updated_at,id"
          />
          <BaseInput v-model="syncPageSize" label="每页行数" placeholder="200" />
        </div>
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
        </template>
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
