<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import { fetchAuditEventCodes, fetchAuditLogs, type AdminRow } from '@/api/endpoints'
import {
  COMMON_STATUS_LABELS,
  SUBJECT_TYPE_LABELS,
  eventCodeLabel,
  labelOf,
  objectTypeLabel,
} from '@/utils/labels'

const rows = ref<AdminRow[]>([])
const eventCodes = ref<string[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const loading = ref(false)
const error = ref('')

const filters = reactive({
  eventCode: '',
  objectType: '',
  objectId: '',
  subjectId: '',
  createdBy: '',
  result: '',
  from: '',
  to: '',
})

const columns: TableColumn[] = [
  { key: 'createdAt', title: '时间', width: '170px', mono: true },
  { key: 'eventCode', title: '事件', width: '210px', mono: true },
  { key: 'createdBy', title: '操作者', width: '130px' },
  { key: 'object', title: '对象' },
  { key: 'subjectId', title: '主体', width: '120px', mono: true },
  { key: 'result', title: '结果', width: '90px' },
  { key: 'actions', title: '详情', width: '80px' },
]

const message = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback)
const fmt = (value: unknown) =>
  typeof value === 'string' && value ? value.replace('T', ' ').slice(0, 19) : '—'
const isoOf = (local: string): string | undefined => {
  if (!local) return undefined
  const ts = Date.parse(local)
  return Number.isNaN(ts) ? undefined : new Date(ts).toISOString()
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const res = await fetchAuditLogs({
      eventCode: filters.eventCode || undefined,
      objectType: filters.objectType.trim() || undefined,
      objectId: filters.objectId.trim() || undefined,
      subjectId: filters.subjectId.trim() || undefined,
      createdBy: filters.createdBy.trim() || undefined,
      result: filters.result || undefined,
      from: isoOf(filters.from),
      to: isoOf(filters.to),
      page: page.value,
      pageSize,
    })
    rows.value = res.items
    total.value = res.total
  } catch (e) {
    error.value = message(e, '审计日志加载失败')
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  await load()
  try {
    eventCodes.value = await fetchAuditEventCodes()
  } catch {
    /* 下拉失败不影响列表 */
  }
})

const pages = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
function search(): void {
  page.value = 1
  void load()
}
function reset(): void {
  Object.assign(filters, {
    eventCode: '', objectType: '', objectId: '', subjectId: '',
    createdBy: '', result: '', from: '', to: '',
  })
  search()
}
function goto(next: number): void {
  page.value = Math.min(Math.max(1, next), pages.value)
  void load()
}

const detailOpen = ref(false)
const detail = ref<AdminRow | null>(null)
function inspect(row: AdminRow): void {
  detail.value = row
  detailOpen.value = true
}
const detailJson = computed(() => {
  const value = detail.value?.detailJson
  try {
    return JSON.stringify(value ?? {}, null, 2)
  } catch {
    return String(value)
  }
})
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <p class="page-kicker">系统配置 · 审计</p>
        <h1 class="page-title">操作日志</h1>
        <p class="page-desc">查询登录、配置变更、发布与外部写操作的审计记录（只读，时间倒序）。</p>
      </div>
      <div class="head-actions">
        <span class="total">共 {{ total }} 条</span>
      </div>
    </header>

    <section class="filters">
      <label class="select-field">
        <span>事件</span>
        <select v-model="filters.eventCode" @change="search">
          <option value="">全部事件</option>
          <option v-for="code in eventCodes" :key="code" :value="code">{{ eventCodeLabel(code) }}</option>
        </select>
      </label>
      <BaseInput v-model="filters.objectType" label="对象类型" placeholder="如 datasource（数据源）" @keyup.enter="search" />
      <BaseInput v-model="filters.objectId" label="对象 ID" @keyup.enter="search" />
      <BaseInput v-model="filters.subjectId" label="主体" placeholder="用户 ID / 名称" @keyup.enter="search" />
      <BaseInput v-model="filters.createdBy" label="操作者" @keyup.enter="search" />
      <label class="select-field">
        <span>结果</span>
        <select v-model="filters.result" @change="search">
          <option value="">全部</option>
          <option value="SUCCESS">成功</option>
          <option value="DENIED">拒绝</option>
        </select>
      </label>
      <label class="time-field">
        <span>开始</span>
        <input v-model="filters.from" type="datetime-local" />
      </label>
      <label class="time-field">
        <span>结束</span>
        <input v-model="filters.to" type="datetime-local" />
      </label>
      <div class="actions">
        <BaseButton type="primary" @click="search">查询</BaseButton>
        <BaseButton @click="reset">重置</BaseButton>
        <BaseButton @click="load">刷新</BaseButton>
      </div>
    </section>

    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable v-else :columns="columns" :rows="rows" :loading="loading" row-key="logId">
      <template #cell-createdAt="{ value }"><span class="mono">{{ fmt(value) }}</span></template>
      <template #cell-eventCode="{ value }">
        <span class="event-cell" :title="String(value)">{{ eventCodeLabel(value) }}</span>
      </template>
      <template #cell-object="{ row }">
        <span class="obj">
          <span class="obj-type">{{ objectTypeLabel((row as AdminRow).objectType) }}</span>
          <span>{{ (row as AdminRow).objectId ?? '' }}</span>
        </span>
      </template>
      <template #cell-result="{ value }">
        <StatusTag :tone="value === 'SUCCESS' ? 'ok' : 'critical'" :text="labelOf(COMMON_STATUS_LABELS, value)" />
      </template>
      <template #cell-actions="{ row }">
        <BaseButton @click.stop="inspect(row as AdminRow)">查看</BaseButton>
      </template>
    </BaseTable>

    <div v-if="pages > 1" class="pager">
      <BaseButton :disabled="page <= 1" @click="goto(page - 1)">上一页</BaseButton>
      <span>{{ page }} / {{ pages }}</span>
      <BaseButton :disabled="page >= pages" @click="goto(page + 1)">下一页</BaseButton>
    </div>

    <BaseDrawer v-model:open="detailOpen" title="审计详情" :width="640">
      <div v-if="detail" class="detail">
        <dl>
          <dt>时间</dt><dd class="mono">{{ fmt(detail.createdAt) }}</dd>
          <dt>事件</dt><dd>{{ eventCodeLabel(detail.eventCode) }} <code class="raw">{{ detail.eventCode }}</code></dd>
          <dt>结果</dt><dd><StatusTag :tone="detail.result === 'SUCCESS' ? 'ok' : 'critical'" :text="labelOf(COMMON_STATUS_LABELS, detail.result)" /></dd>
          <dt>操作者</dt><dd>{{ detail.createdBy ?? '—' }}</dd>
          <dt>主体</dt><dd>{{ labelOf(SUBJECT_TYPE_LABELS, detail.subjectType) }} / <span class="mono">{{ detail.subjectId ?? '—' }}</span></dd>
          <dt>对象</dt><dd>{{ objectTypeLabel(detail.objectType) }} / <span class="mono">{{ detail.objectId ?? '—' }}</span></dd>
          <dt>请求 ID</dt><dd class="mono">{{ detail.requestId ?? '—' }}</dd>
          <dt>明细</dt>
          <dd><pre class="json">{{ detailJson }}</pre></dd>
        </dl>
      </div>
      <template #footer>
        <BaseButton @click="detailOpen = false">关闭</BaseButton>
      </template>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.page { width: 100%; }
.page-kicker { margin-bottom: 6px; color: var(--acc); font: 9.5px/1 var(--font-mono); letter-spacing: 0.18em; text-transform: uppercase; }
.head-actions { display: flex; align-items: center; gap: 10px; justify-content: flex-end; }
.total { color: var(--txt-3); font: 11px var(--font-mono); }
.filters {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: 13px;
  border: 1px solid var(--glass-line-soft);
  background: rgba(255, 255, 255, 0.024);
  box-shadow: var(--edge);
}
.filters :deep(.ui-field) { width: 150px; }
.select-field, .time-field { display: flex; flex-direction: column; gap: 5px; }
.select-field > span, .time-field > span { color: var(--txt-2); font-size: 11.5px; }
.select-field select, .time-field input { height: 32px; padding: 0 9px; border: 1px solid var(--line); border-radius: 9px; background: rgba(0, 0, 0, 0.24); color: var(--txt); font-size: 11.5px; }
.select-field select { min-width: 170px; }
.actions { display: flex; gap: 8px; }
.mono { font-family: var(--font-mono); font-size: 11px; color: var(--txt-2); }
.obj { display: inline-flex; gap: 8px; align-items: baseline; }
.obj .obj-type { color: var(--txt-2); font-size: 11.5px; }
.obj span { color: var(--txt-3); font-size: 10.5px; }
.event-cell { color: var(--txt); font-size: 12px; }
.raw { margin-left: 6px; font: 10px var(--font-mono); color: var(--txt-3); }
.pager { display: flex; align-items: center; justify-content: center; gap: 14px; margin-top: 16px; color: var(--txt-2); font-size: 11.5px; }
.detail dl { display: grid; grid-template-columns: 76px minmax(0, 1fr); gap: 12px; font-size: 12px; }
.detail dt { color: var(--txt-3); }
.detail dd { color: var(--txt); overflow-wrap: anywhere; }
.detail code { font: 11px var(--font-mono); color: var(--txt-2); }
.json { margin: 0; padding: 12px; max-height: 360px; overflow: auto; border: 1px solid var(--line); border-radius: 10px; background: rgba(0, 0, 0, 0.24); font: 11px/1.6 var(--font-mono); color: var(--txt-2); white-space: pre-wrap; }
</style>
