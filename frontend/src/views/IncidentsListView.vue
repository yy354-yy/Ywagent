<script setup lang="ts">
/* 事件中心（M4-54 交互重构）
 * 面向普通用户：先讲清「事件是什么、现在到哪一步、下一步点什么」，再给真实数据。
 * 数据契约：GET /api/v1/incidents 仅返回事件编号/标题/状态/业务/环境/触发与恢复时间/复核状态，
 * 不再展示后端未提供的严重度与资产列。 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import { INCIDENT_STATUS_LABELS, REVIEW_STATUS_LABELS, labelOf } from '@/utils/labels'
import type { IncidentListItem } from '@/api/types'
import { useIncidentStore } from '@/stores/incident'

const router = useRouter()
const incident = useIncidentStore()

const page = ref(1)
const pageSize = 10
const statusFilter = ref('')
const businessFilter = ref('')

/** 与后端 incident/models.py 的真实状态一致（ACTIVE / RECOVERING / RECOVERED / CLOSED / MERGED） */
const STATUS_OPTIONS = [
  { value: '', label: '全部' },
  { value: 'ACTIVE', label: '处理中' },
  { value: 'RECOVERING', label: '回落确认中' },
  { value: 'RECOVERED', label: '已恢复' },
  { value: 'CLOSED', label: '已关闭' },
  { value: 'MERGED', label: '已合并' },
]

/** 业务域由真实数据累积得出，不再写死「交易域/库存域/平台域」 */
const businessCache = ref<string[]>([])
const businessOptions = computed(() => ['', ...businessCache.value])

function collectBusiness(items: IncidentListItem[]): void {
  const set = new Set(businessCache.value)
  for (const it of items) if (it.business) set.add(it.business)
  businessCache.value = [...set].sort((a, b) => a.localeCompare(b, 'zh-CN'))
}

function statusTone(s: string): 'ok' | 'warning' | 'critical' | 'neutral' {
  if (['CLOSED', 'RECOVERED'].includes(s)) return 'ok'
  if (['ACTIVE', 'RECOVERING'].includes(s)) return 'warning'
  return 'neutral'
}

function reviewTone(s?: string | null): 'ok' | 'warning' | 'neutral' {
  if (s === 'REVIEWED') return 'ok'
  if (s === 'PENDING') return 'warning'
  return 'neutral'
}

function fmtTime(ts?: string | null): string {
  if (!ts) return '—'
  const t = ts.replace('T', ' ').replace('Z', '')
  return t.slice(0, 16)
}

function groupStatusLabel(s: string): string {
  return labelOf(INCIDENT_STATUS_LABELS, s)
}

function reviewText(s?: string | null): string {
  if (!s) return '未开始'
  return labelOf(REVIEW_STATUS_LABELS, s)
}

function load(): void {
  void incident.loadList({
    status: statusFilter.value || undefined,
    business: businessFilter.value || undefined,
    page: page.value,
    pageSize,
  }).then(() => {
    if (incident.list) collectBusiness(incident.list.items)
  })
}

onMounted(load)
watch([statusFilter, businessFilter], () => {
  page.value = 1
  load()
})

const columns: TableColumn[] = [
  { key: 'bizNo', title: '事件编号', width: '190px', mono: true },
  { key: 'title', title: '事件标题' },
  { key: 'status', title: '当前状态', width: '132px' },
  { key: 'environment', title: '环境', width: '100px' },
  { key: 'firstAlertAt', title: '首次告警', width: '150px', mono: true },
  { key: 'reviewStatus', title: '复核', width: '96px' },
]

function openDetail(row: unknown): void {
  const it = row as IncidentListItem
  const ref = it.bizNo || it.publicId
  if (ref) void router.push(`/incidents/${ref}`)
}

</script>

<template>
  <ListPageTemplate
    v-model:page="page"
    title="事件中心"
    :total="incident.list?.total ?? 0"
    :page-size="pageSize"
    :loading="incident.loading"
    @update:page="load"
  >
    <template #actions>
      <button class="ghost-action" type="button" :disabled="incident.loading" @click="load">
        <AppIcon name="refresh" :size="13" />刷新
      </button>
    </template>

    <template #filters>
      <div class="seg" role="tablist" aria-label="按状态筛选事件">
        <button
          v-for="o in STATUS_OPTIONS"
          :key="o.value"
          type="button"
          role="tab"
          class="seg-btn"
          :class="{ on: statusFilter === o.value }"
          :aria-selected="statusFilter === o.value"
          @click="statusFilter = o.value"
        >
          {{ o.label }}
        </button>
      </div>
      <span class="filter-sep" />
      <label class="filter-label">
        <span>业务域</span>
        <select v-model="businessFilter" class="filter-select" aria-label="按业务域筛选">
          <option v-for="b in businessOptions" :key="b" :value="b">{{ b || '全部业务' }}</option>
        </select>
      </label>
    </template>


    <ErrorState v-if="incident.error" :text="incident.error" @retry="load" />
    <BaseTable
      v-else
      :columns="columns"
      :rows="incident.list?.items ?? []"
      row-key="bizNo"
      :loading="incident.loading"
      class="clickable"
      @row-click="openDetail"
    >
      <template #cell-bizNo="{ value }">
        <span class="biz-no">{{ value }}</span>
      </template>
      <template #cell-title="{ value }">
        <span class="row-title">{{ value || '—' }}</span>
      </template>
      <template #cell-status="{ value }">
        <StatusTag :tone="statusTone(String(value))" :text="groupStatusLabel(String(value))" />
      </template>
      <template #cell-environment="{ value }">
        <span class="dim">{{ value || '—' }}</span>
      </template>
      <template #cell-firstAlertAt="{ value }">
        <span class="mono dim">{{ fmtTime(value as string | null) }}</span>
      </template>
      <template #cell-reviewStatus="{ value }">
        <StatusTag
          :tone="reviewTone(value as string | null)"
          :text="reviewText(value as string | null)"
        />
      </template>
      <template #empty>
        <EmptyState text="当前筛选下没有事件" hint="把状态切回「全部」，或换一个业务域再试" />
      </template>
    </BaseTable>
  </ListPageTemplate>
</template>

<style scoped>
.ghost-action {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 11px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.03);
  color: var(--txt-2);
  font-size: 11.5px;
}
.ghost-action:hover:not(:disabled) {
  border-color: var(--line-strong);
  background: rgba(255, 255, 255, 0.06);
  color: var(--txt);
}
.ghost-action:disabled {
  opacity: 0.5;
}
.seg {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: 10px;
  border: 1px solid var(--glass-line-soft);
  background: rgba(0, 0, 0, 0.22);
}
.seg-btn {
  height: 26px;
  padding: 0 10px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--txt-3);
  font-size: 11px;
  white-space: nowrap;
}
.seg-btn:hover {
  color: var(--txt-2);
}
.seg-btn.on {
  color: var(--txt);
  background: linear-gradient(150deg, rgba(255, 255, 255, 0.13), rgba(255, 255, 255, 0.045));
  box-shadow: var(--edge-strong), 0 2px 6px rgba(0, 0, 0, 0.25);
}
.filter-sep {
  width: 1px;
  height: 18px;
  background: var(--line);
  margin: 0 2px;
}
.filter-label {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 11.5px;
  color: var(--txt-3);
}
.filter-select {
  height: 30px;
  padding: 0 10px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.22);
  color: var(--txt);
  font-size: 11.5px;
  cursor: pointer;
}
.filter-select:hover {
  border-color: var(--line-strong);
}
.biz-no {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--txt-2);
}
.row-title {
  font-weight: 550;
  color: var(--txt);
}
.dim {
  color: var(--txt-3);
}
.clickable :deep(tbody tr) {
  cursor: pointer;
}
@media (max-width: 1100px) {
  .seg {
    flex-wrap: wrap;
  }
}
</style>
